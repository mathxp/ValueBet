from datetime import timedelta

from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from db_models.models import Equipo, Partido
from ml_models.predictor import (
    MatchPredictor,
    _poisson_pmf,
    distribucion_goles_totales,
    probabilidad_over,
    probabilidades_1x2_por_poisson,
)


class PoissonPmfTests(SimpleTestCase):
    def test_suma_a_uno_aproximadamente(self):
        total = sum(_poisson_pmf(k, 2.0) for k in range(60))
        self.assertAlmostEqual(total, 1.0, places=3)


class Probabilidades1x2Tests(SimpleTestCase):
    def test_suman_uno(self):
        probs = probabilidades_1x2_por_poisson(1.8, 0.9)
        self.assertAlmostEqual(sum(probs.values()), 1.0, places=3)

    def test_favorito_correcto(self):
        probs = probabilidades_1x2_por_poisson(2.5, 0.8)
        self.assertGreater(probs["LOCAL"], probs["VISITANTE"])
        self.assertGreater(probs["LOCAL"], probs["EMPATE"])

    def test_partido_parejo_da_mas_empate_que_uno_dispar(self):
        probs_parejo = probabilidades_1x2_por_poisson(1.2, 1.2)
        probs_dispar = probabilidades_1x2_por_poisson(3.0, 0.3)
        self.assertGreater(probs_parejo["EMPATE"], probs_dispar["EMPATE"])


class DistribucionGolesTotalesTests(SimpleTestCase):
    def test_distribucion_suma_uno(self):
        dist = distribucion_goles_totales(1.5, 1.2)
        self.assertAlmostEqual(sum(dist.values()), 1.0, places=3)

    def test_probabilidad_over_decrece_con_la_linea(self):
        dist = distribucion_goles_totales(1.5, 1.2)
        p_05 = probabilidad_over(dist, 0.5)
        p_25 = probabilidad_over(dist, 2.5)
        p_45 = probabilidad_over(dist, 4.5)
        self.assertGreater(p_05, p_25)
        self.assertGreater(p_25, p_45)


class MatchPredictorTests(TestCase):
    def setUp(self):
        self.local = Equipo.objects.create(nombre="Local FC", api_football_id=91001)
        self.visita = Equipo.objects.create(nombre="Visita FC", api_football_id=91002)

    def _crear_partido(self, metricas):
        return Partido.objects.create(
            equipo_local=self.local,
            equipo_visitante=self.visita,
            fecha_hora=timezone.now() + timedelta(days=1),
            metricas_avanzadas=metricas,
        )

    def test_sin_xg_predecir_goles_retorna_none(self):
        partido = self._crear_partido({})
        self.assertIsNone(MatchPredictor().predecir_goles(partido))

    def test_sin_xg_predecir_retorna_none(self):
        """Corrección deliberada: sin datos reales, el sistema se abstiene en
        vez de usar un prior inventado -- ver docstring de predictor.py."""
        partido = self._crear_partido({})
        self.assertIsNone(MatchPredictor().predecir(partido))

    def test_con_xg_predecir_goles_retorna_la_proyeccion(self):
        partido = self._crear_partido({"xg_local": 1.8, "xg_visitante": 0.9})
        self.assertEqual(MatchPredictor().predecir_goles(partido), (1.8, 0.9))

    def test_con_xg_predecir_da_probabilidades_validas(self):
        partido = self._crear_partido({"xg_local": 1.8, "xg_visitante": 0.9})
        probs = MatchPredictor().predecir(partido)
        self.assertAlmostEqual(sum(probs.values()), 1.0, places=3)
        self.assertGreater(probs["LOCAL"], probs["VISITANTE"])

    def test_probabilidad_over_none_sin_datos(self):
        partido = self._crear_partido({})
        self.assertIsNone(MatchPredictor().predecir_probabilidad_over(partido, 2.5))

    def test_probabilidad_over_con_datos(self):
        partido = self._crear_partido({"xg_local": 2.0, "xg_visitante": 1.5})
        prob = MatchPredictor().predecir_probabilidad_over(partido, 2.5)
        self.assertGreater(prob, 0.0)
        self.assertLess(prob, 1.0)


class DobleOportunidadTests(TestCase):
    def setUp(self):
        self.local = Equipo.objects.create(nombre="DO Local", api_football_id=91003)
        self.visita = Equipo.objects.create(nombre="DO Visita", api_football_id=91004)

    def _crear_partido(self, metricas):
        return Partido.objects.create(
            equipo_local=self.local,
            equipo_visitante=self.visita,
            fecha_hora=timezone.now() + timedelta(days=1),
            metricas_avanzadas=metricas,
        )

    def test_sin_datos_retorna_none(self):
        partido = self._crear_partido({})
        self.assertIsNone(MatchPredictor().predecir_probabilidad_doble_oportunidad(partido, "1X"))

    def test_es_exactamente_la_suma_de_las_dos_probabilidades_1x2(self):
        """Doble Oportunidad no se estima aparte -- es la suma exacta de dos
        resultados de 1X2 mutuamente excluyentes, no una aproximación."""
        partido = self._crear_partido({"xg_local": 1.8, "xg_visitante": 0.9})
        predictor = MatchPredictor()

        prob_1x = predictor.predecir_probabilidad_doble_oportunidad(partido, "1X")
        prob_local = predictor.predecir_probabilidad_1x2(partido, "LOCAL")
        prob_empate = predictor.predecir_probabilidad_1x2(partido, "EMPATE")
        self.assertAlmostEqual(prob_1x, prob_local + prob_empate, places=9)

    def test_las_tres_selecciones_sumadas_dan_el_doble_de_uno(self):
        """1X + 12 + X2 = (L+E) + (L+V) + (E+V) = 2*(L+E+V) = 2 -- cada
        resultado del 1X2 aparece en exactamente dos de las tres selecciones."""
        partido = self._crear_partido({"xg_local": 1.3, "xg_visitante": 1.1})
        predictor = MatchPredictor()

        total = sum(
            predictor.predecir_probabilidad_doble_oportunidad(partido, sel) for sel in ("1X", "12", "X2")
        )
        self.assertAlmostEqual(total, 2.0, places=3)

    def test_seleccion_invalida_retorna_none(self):
        partido = self._crear_partido({"xg_local": 1.5, "xg_visitante": 1.0})
        self.assertIsNone(MatchPredictor().predecir_probabilidad_doble_oportunidad(partido, "ZZ"))


class ProbabilidadesCombinadasTests(TestCase):
    def setUp(self):
        from db_models.models import Equipo

        self.local = Equipo.objects.create(nombre="A", api_football_id=901)
        self.visita = Equipo.objects.create(nombre="B", api_football_id=902)
        self.partido = Partido.objects.create(
            equipo_local=self.local,
            equipo_visitante=self.visita,
            fecha_hora=timezone.now(),
            metricas_avanzadas={"xg_local": 1.5, "xg_visitante": 1.0},
        )

    def test_sin_cuotas_usa_solo_modelo(self):
        probs, usa_mercado = MatchPredictor().probabilidades_1x2_combinadas(self.partido)
        self.assertFalse(usa_mercado)
        self.assertAlmostEqual(sum(probs.values()), 1.0, places=6)

    def test_con_cuotas_mezcla_y_quita_margen(self):
        from db_models.models import HistorialCuotas

        for seleccion, cuota in (("LOCAL", "1.50"), ("EMPATE", "4.00"), ("VISITANTE", "6.00")):
            HistorialCuotas.objects.create(
                partido=self.partido, origen="Bet365", mercado="1X2", seleccion=seleccion, cuota_back=cuota
            )
        predictor = MatchPredictor()
        solo_modelo, _ = predictor.probabilidades_1x2_combinadas(
            Partido.objects.create(
                equipo_local=self.local,
                equipo_visitante=self.visita,
                fecha_hora=timezone.now(),
                metricas_avanzadas={"xg_local": 1.5, "xg_visitante": 1.0},
            )
        )
        mercado = predictor.probabilidades_1x2_mercado(self.partido)
        self.assertAlmostEqual(sum(mercado.values()), 1.0, places=6)

        probs, usa_mercado = predictor.probabilidades_1x2_combinadas(self.partido)
        self.assertTrue(usa_mercado)
        w = MatchPredictor.PESO_MODELO_VS_MERCADO
        self.assertAlmostEqual(probs["LOCAL"], w * solo_modelo["LOCAL"] + (1 - w) * mercado["LOCAL"], places=6)


class CuotasCierreRespaldoTests(TestCase):
    def test_usa_cuotas_de_cierre_si_no_hay_historial(self):
        local = Equipo.objects.create(nombre="L", api_football_id=97001)
        visita = Equipo.objects.create(nombre="V", api_football_id=97002)
        partido = Partido.objects.create(
            equipo_local=local, equipo_visitante=visita, liga="Primera División", temporada="2024",
            fecha_hora=timezone.now(), estado=Partido.Estado.FINALIZADO,
            metricas_avanzadas={"cuotas_cierre": {"1X2": {"LOCAL": 2.0, "EMPATE": 4.0, "VISITANTE": 4.0},
                                                  "OU25": {"OVER": 2.0, "UNDER": 2.0}}},
        )
        p = MatchPredictor()
        self.assertAlmostEqual(p.probabilidades_1x2_mercado(partido)["LOCAL"], 0.5)
        self.assertAlmostEqual(p.probabilidad_over_mercado(partido, 2.5), 0.5)
