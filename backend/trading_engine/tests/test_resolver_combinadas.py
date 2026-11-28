from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from db_models.models import AnalisisPartido, Combinada, Equipo, Partido
from trading_engine.combinador import resolver_combinadas_aceptadas


class ResolverCombinadasTests(TestCase):
    def setUp(self):
        self.eq = [Equipo.objects.create(nombre=f"E{i}", api_football_id=98100 + i) for i in range(6)]

    def _pata(self, i, mercado, seleccion, resultado=None):
        partido = Partido.objects.create(
            equipo_local=self.eq[2 * i], equipo_visitante=self.eq[2 * i + 1], temporada="2026",
            fecha_hora=timezone.now() - timedelta(hours=3 - i),
            estado=Partido.Estado.FINALIZADO if resultado else Partido.Estado.PROGRAMADO,
            resultado=resultado or {},
        )
        return AnalisisPartido.objects.create(
            partido=partido, mercado=mercado, seleccion_evaluada=seleccion, probabilidad_seleccion=0.7,
            cuota_mercado=Decimal("1.5"), recomendacion=AnalisisPartido.Recomendacion.NO_BET,
        )

    def _combinada(self, patas):
        c = Combinada.objects.create(
            cuota_combinada=Decimal("3.072"), probabilidad_combinada=0.3, valor_esperado=0.0,
            kelly_fraccion_usada=0.0, stake=Decimal("3000"), estado=Combinada.Estado.ACEPTADA,
        )
        c.patas.set(patas)
        return c

    def test_doble_oportunidad_se_evalua(self):
        pata = self._pata(0, "DOBLE_OPORTUNIDAD", "1X", {"local": 1, "visitante": 1})
        pata.reconciliar()
        self.assertTrue(pata.prediccion_acertada)
        pata2 = self._pata(1, "DOBLE_OPORTUNIDAD", "1X", {"local": 0, "visitante": 2})
        pata2.reconciliar()
        self.assertFalse(pata2.prediccion_acertada)

    def test_queda_pendiente_mientras_falten_partidos(self):
        c = self._combinada([
            self._pata(0, "DOBLE_OPORTUNIDAD", "1X", {"local": 3, "visitante": 1}),
            self._pata(1, "1X2", "LOCAL"),
        ])
        with mock.patch("trading_engine.notificaciones.notificar"):
            self.assertEqual(resolver_combinadas_aceptadas(), 0)
        c.refresh_from_db()
        self.assertEqual(c.estado, Combinada.Estado.ACEPTADA)

    def test_gana_si_todas_aciertan(self):
        c = self._combinada([
            self._pata(0, "DOBLE_OPORTUNIDAD", "1X", {"local": 3, "visitante": 1}),
            self._pata(1, "1X2", "LOCAL", {"local": 2, "visitante": 0}),
            self._pata(2, "1X2", "LOCAL", {"local": 1, "visitante": 0}),
        ])
        with mock.patch("trading_engine.notificaciones.notificar") as notif:
            self.assertEqual(resolver_combinadas_aceptadas(), 1)
        c.refresh_from_db()
        self.assertEqual(c.estado, Combinada.Estado.GANADA)
        self.assertEqual(c.pnl, Decimal("6216.00"))
        notif.assert_called_once()

    def test_pierde_apenas_falla_una_aunque_falten_otras(self):
        c = self._combinada([
            self._pata(0, "1X2", "LOCAL", {"local": 0, "visitante": 0}),
            self._pata(1, "1X2", "LOCAL"),
        ])
        with mock.patch("trading_engine.notificaciones.notificar"):
            resolver_combinadas_aceptadas()
        c.refresh_from_db()
        self.assertEqual(c.estado, Combinada.Estado.PERDIDA)
        self.assertEqual(c.pnl, Decimal("-3000"))
