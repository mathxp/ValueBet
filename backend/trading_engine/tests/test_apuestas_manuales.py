from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from db_models.models import Combinada, Equipo, Operacion, Partido
from trading_engine.apuestas_manuales import acerto, resolver_operaciones_aceptadas


class ApuestasManualesTests(TestCase):
    def setUp(self):
        self.a = Equipo.objects.create(nombre="Local", api_football_id=97101)
        self.b = Equipo.objects.create(nombre="Visita", api_football_id=97102)
        self.c = Equipo.objects.create(nombre="Otro", api_football_id=97103)
        for i in range(8):
            Partido.objects.create(
                equipo_local=self.a, equipo_visitante=self.b, liga="Primera División", temporada="2026",
                fecha_hora=timezone.now() - timedelta(days=10 + i * 7), estado=Partido.Estado.FINALIZADO,
                resultado={"local": 2, "visitante": 1},
            )
        self.jugado = Partido.objects.create(
            equipo_local=self.a, equipo_visitante=self.b, liga="Primera División", temporada="2026",
            fecha_hora=timezone.now() - timedelta(hours=5), estado=Partido.Estado.FINALIZADO,
            resultado={"local": 1, "visitante": 1},
        )
        self.proximo = Partido.objects.create(
            equipo_local=self.b, equipo_visitante=self.a, liga="Primera División", temporada="2026",
            fecha_hora=timezone.now() + timedelta(days=2), estado=Partido.Estado.PROGRAMADO,
        )

    def test_acerto_por_mercado(self):
        self.assertTrue(acerto(self.jugado, "1X2", "EMPATE"))
        self.assertTrue(acerto(self.jugado, "DOBLE_OPORTUNIDAD", "X2"))
        self.assertFalse(acerto(self.jugado, "DOBLE_OPORTUNIDAD", "12"))
        self.assertFalse(acerto(self.jugado, "OVER_UNDER_2.5", "OVER"))
        self.assertTrue(acerto(self.jugado, "OVER_UNDER_1.5", "OVER"))
        self.assertIsNone(acerto(self.proximo, "1X2", "LOCAL"))

    def test_opciones_trae_probabilidades(self):
        datos = self.client.get("/api/apuestas/opciones/").json()
        ids = {x["partido"]["id"] for x in datos}
        self.assertIn(self.proximo.id, ids)
        probs = next(x for x in datos if x["partido"]["id"] == self.proximo.id)["probabilidades"]
        self.assertAlmostEqual(sum(probs["1X2"].values()), 1.0, places=3)
        self.assertIn("OVER", probs["OVER_UNDER_2.5"])

    def test_simple_ya_jugada_se_resuelve_al_tiro(self):
        with mock.patch("trading_engine.notificaciones.notificar"):
            resp = self.client.post(
                "/api/apuestas/registrar/",
                {"patas": [{"partido_id": self.jugado.id, "mercado": "DOBLE_OPORTUNIDAD", "seleccion": "1X", "cuota": "1.30"}], "stake": "1000"},
                content_type="application/json",
            )
        self.assertEqual(resp.status_code, 201, resp.content)
        op = Operacion.objects.get(pk=resp.json()["id"])
        self.assertEqual(op.estado, Operacion.Estado.GANADA)
        self.assertEqual(op.pnl, Decimal("300.00"))

    def test_combinada_queda_pendiente_y_luego_se_resuelve(self):
        resp = self.client.post(
            "/api/apuestas/registrar/",
            {
                "patas": [
                    {"partido_id": self.jugado.id, "mercado": "1X2", "seleccion": "EMPATE"},
                    {"partido_id": self.proximo.id, "mercado": "OVER_UNDER_2.5", "seleccion": "UNDER"},
                ],
                "cuota_total": "5.10",
                "stake": "200",
            },
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 201, resp.content)
        comb = Combinada.objects.get(pk=resp.json()["id"])
        self.assertEqual(comb.estado, Combinada.Estado.ACEPTADA)
        self.assertEqual(comb.cuota_combinada, Decimal("5.100"))
        self.assertGreater(comb.probabilidad_combinada, 0)

    def test_validaciones(self):
        def post(cuerpo):
            return self.client.post("/api/apuestas/registrar/", cuerpo, content_type="application/json")

        self.assertEqual(post({"patas": [], "stake": "10"}).status_code, 400)
        repetido = {"partido_id": self.proximo.id, "mercado": "1X2", "seleccion": "LOCAL", "cuota": "2"}
        self.assertEqual(post({"patas": [repetido, repetido], "stake": "10"}).status_code, 400)
        self.assertEqual(post({"patas": [{**repetido, "seleccion": "X"}], "stake": "10"}).status_code, 400)
        self.assertEqual(post({"patas": [{**repetido, "cuota": None}], "stake": "10"}).status_code, 400)
        self.assertEqual(post({"patas": [repetido], "stake": "-5"}).status_code, 400)

    def test_resolver_pipeline(self):
        op = Operacion.objects.create(
            partido=self.jugado, mercado="1X2", seleccion="LOCAL", probabilidad_modelo=0.5,
            cuota_apostada=Decimal("2"), valor_esperado=0.0, kelly_fraccion_usada=0.0, stake=Decimal("100"),
            estado=Operacion.Estado.ACEPTADA,
        )
        with mock.patch("trading_engine.notificaciones.notificar"):
            self.assertEqual(resolver_operaciones_aceptadas(), 1)
        op.refresh_from_db()
        self.assertEqual(op.estado, Operacion.Estado.PERDIDA)
