from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from db_models.models import Equipo, Partido, PronosticoRegistrado
from ml_models.pronosticos import etiqueta_fecha, evaluar_registrados, registrar_proximos


def _partido(local, visita, dias, estado=Partido.Estado.FINALIZADO, resultado=None, liga="Primera División", **extra):
    return Partido.objects.create(
        equipo_local=local,
        equipo_visitante=visita,
        liga=liga,
        temporada="2026",
        fecha_hora=timezone.now() + timedelta(days=dias),
        estado=estado,
        resultado=resultado or {},
        **extra,
    )


class PronosticosTests(TestCase):
    def setUp(self):
        self.a = Equipo.objects.create(nombre="A", api_football_id=95001)
        self.b = Equipo.objects.create(nombre="B", api_football_id=95002)
        for i in range(8):
            _partido(self.a, self.b, -(i + 1) * 7, resultado={"local": 2, "visitante": 0})

    def test_etiqueta_fecha_liga_y_copa(self):
        prox = _partido(self.a, self.b, 3, estado=Partido.Estado.PROGRAMADO)
        self.assertEqual(etiqueta_fecha(prox), "Fecha 9")
        copa = _partido(
            self.a, self.b, 5, estado=Partido.Estado.PROGRAMADO, liga="Copa Chile",
            metricas_avanzadas={"ronda": "Semifinal · ida"},
        )
        self.assertEqual(etiqueta_fecha(copa), "Semifinal · ida")

    def test_registra_y_evalua(self):
        from ml_models.tasks import project_xg_for_upcoming_matches

        prox = _partido(self.a, self.b, 2, estado=Partido.Estado.PROGRAMADO)
        project_xg_for_upcoming_matches(hours_ahead=24 * 21)
        self.assertEqual(registrar_proximos(), 1)
        reg = PronosticoRegistrado.objects.get(partido=prox)
        self.assertEqual(reg.pick_1x2, "LOCAL")
        self.assertEqual(reg.pick_seguro, "1X")

        prox.estado = Partido.Estado.FINALIZADO
        prox.resultado = {"local": 1, "visitante": 1}
        prox.save()
        self.assertEqual(evaluar_registrados(), 1)
        reg.refresh_from_db()
        self.assertFalse(reg.acierto_1x2)
        self.assertTrue(reg.acierto_seguro)
        # 1-1 = 2 goles: acierta solo si el pick era "menos de 2.5"
        self.assertEqual(reg.acierto_goles, reg.pick_goles == "UNDER")

    def test_resumen_separa_competiciones_y_trae_baseline(self):
        from ml_models.pronosticos import resumen_temporada

        def reg(partido, comp, a1x2, seguro, goles):
            PronosticoRegistrado.objects.create(
                partido=partido, competicion=comp, etiqueta_fecha="F", prob_local=0.5, prob_empate=0.25,
                prob_visitante=0.25, pick_1x2="LOCAL", pick_seguro="1X", prob_seguro=0.75, pick_goles="UNDER",
                prob_goles=0.55, acierto_1x2=a1x2, acierto_seguro=seguro, acierto_goles=goles, reconstruido=True,
            )

        liga = list(Partido.objects.filter(liga="Primera División")[:2])
        liga[1].resultado = {"local": 0, "visitante": 1}
        liga[1].save()
        reg(liga[0], "Liga de Primera", True, True, True)
        reg(liga[1], "Liga de Primera", False, False, True)
        copa = _partido(self.a, self.b, -2, liga="Copa Chile", resultado={"local": 3, "visitante": 1})
        reg(copa, "Copa Chile", True, True, False)

        r = resumen_temporada("2026")
        self.assertEqual(r["partidos"], 2)  # solo liga en el nivel superior
        self.assertEqual(r["acierto_1x2"], 0.5)
        self.assertEqual(r["baseline"]["acierto_1x2"], 0.5)  # 2-0 local, 0-1 visita
        self.assertEqual(r["baseline"]["acierto_goles"], 0.0)  # ningún partido de liga pasó 2.5
        self.assertEqual([c["competicion"] for c in r["competiciones"]], ["Copa Chile", "Liga de Primera"])
        self.assertEqual(r["competiciones"][0]["partidos"], 1)
