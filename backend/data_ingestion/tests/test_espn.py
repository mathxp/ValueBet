from datetime import datetime, timezone

from django.test import TestCase

from data_ingestion.equipos import Resolver
from data_ingestion.espn import LIGA_PRINCIPAL, _americana_a_decimal, _sincronizar_evento
from db_models.models import HistorialCuotas
from db_models.models import Equipo, Partido


def _evento(home, away, score_home, score_away, estado="post", odds=None, notas=None, slug=None):
    return {
        "id": "1",
        "date": "2026-11-28T21:00Z",
        "season": {"year": 2026, **({"slug": slug} if slug else {})},
        "status": {"type": {"name": "STATUS_FULL_TIME", "state": estado, "completed": estado == "post"}},
        "competitions": [
            {
                **({"odds": [odds]} if odds else {}),
                "notes": notas or [],
                "competitors": [
                    {"homeAway": "home", "score": score_home, "team": {"displayName": home, "logo": ""}},
                    {"homeAway": "away", "score": score_away, "team": {"displayName": away, "logo": ""}},
                ]
            }
        ],
    }


class SincronizarEventoTests(TestCase):
    def setUp(self):
        self.colo = Equipo.objects.create(nombre="Colo Colo", api_football_id=1)
        self.serena = Equipo.objects.create(nombre="D. La Serena", api_football_id=2)
        self.stats = {"creados": 0, "actualizados": 0, "cuotas": 0, "sin_equipo": set()}

    def test_actualiza_partido_existente_con_alias_de_nombre(self):
        partido = Partido.objects.create(
            equipo_local=self.colo,
            equipo_visitante=self.serena,
            temporada="2026",
            liga=LIGA_PRINCIPAL,
            fecha_hora=datetime(2026, 11, 28, 21, tzinfo=timezone.utc),
        )
        _sincronizar_evento(_evento("Colo-Colo", "La Serena", "3", "1"), LIGA_PRINCIPAL, Resolver(), self.stats)

        partido.refresh_from_db()
        self.assertEqual(partido.estado, Partido.Estado.FINALIZADO)
        self.assertEqual(partido.resultado, {"local": 3, "visitante": 1})
        self.assertEqual(self.stats["actualizados"], 1)
        self.assertEqual(Partido.objects.count(), 1)

    def test_crea_partido_programado_sin_resultado(self):
        _sincronizar_evento(_evento("Colo Colo", "La Serena", "0", "0", estado="pre"), LIGA_PRINCIPAL, Resolver(), self.stats)

        partido = Partido.objects.get()
        self.assertEqual(partido.estado, Partido.Estado.PROGRAMADO)
        self.assertEqual(partido.resultado, {})
        self.assertEqual(self.stats["creados"], 1)

    def test_equipo_desconocido_no_crea_nada(self):
        _sincronizar_evento(_evento("Equipo Fantasma", "La Serena", "1", "0"), LIGA_PRINCIPAL, Resolver(), self.stats)

        self.assertEqual(Partido.objects.count(), 0)
        self.assertEqual(self.stats["sin_equipo"], {"Equipo Fantasma"})


ODDS = {
    "overUnder": 2.5,
    "moneyline": {
        "home": {"close": {"odds": "-120"}},
        "draw": {"close": {"odds": "+285"}},
        "away": {"close": {"odds": "+270"}},
    },
    "total": {"over": {"close": {"odds": "-170"}}, "under": {"close": {"odds": "+120"}}},
}


class CuotasYCopaTests(TestCase):
    def setUp(self):
        self.colo = Equipo.objects.create(nombre="Colo Colo", api_football_id=1)
        self.serena = Equipo.objects.create(nombre="D. La Serena", api_football_id=2)
        self.stats = {"creados": 0, "actualizados": 0, "cuotas": 0, "sin_equipo": set()}

    def test_conversion_cuota_americana(self):
        self.assertEqual(float(_americana_a_decimal("+285")), 3.85)
        self.assertAlmostEqual(float(_americana_a_decimal("-120")), 1.833, places=3)
        self.assertIsNone(_americana_a_decimal("N/A"))

    def test_guarda_cuotas_previas_y_no_duplica(self):
        ev = _evento("Colo Colo", "La Serena", "0", "0", estado="pre", odds=ODDS)
        _sincronizar_evento(ev, LIGA_PRINCIPAL, Resolver(), self.stats)
        _sincronizar_evento(ev, LIGA_PRINCIPAL, Resolver(), self.stats)
        self.assertEqual(HistorialCuotas.objects.filter(mercado="1X2").count(), 3)
        self.assertEqual(HistorialCuotas.objects.filter(mercado="OVER_UNDER_2.5").count(), 2)

    def test_partido_de_copa_guarda_ronda_y_no_choca_con_la_liga(self):
        _sincronizar_evento(_evento("Colo Colo", "La Serena", "2", "0"), LIGA_PRINCIPAL, Resolver(), self.stats)
        copa = _evento(
            "Colo Colo", "La Serena", "0", "0", estado="pre", slug="semifinals",
            notas=[{"headline": "1st Leg"}],
        )
        copa["id"] = "2"
        _sincronizar_evento(copa, "Copa Chile", Resolver(), self.stats)
        self.assertEqual(Partido.objects.count(), 2)
        p = Partido.objects.get(liga="Copa Chile")
        self.assertEqual(p.metricas_avanzadas["ronda"], "Semifinal · ida")


class EstadisticasEspnTests(TestCase):
    RESUMEN = {
        "header": {"competitions": [{"competitors": [
            {"homeAway": "home", "team": {"id": "10"}},
            {"homeAway": "away", "team": {"id": "20"}},
        ]}]},
        "boxscore": {"teams": [
            {"team": {"id": "10"}, "statistics": [{"name": "totalShots", "displayValue": "12"}, {"name": "shotsOnTarget", "displayValue": "5"}, {"name": "possessionPct", "displayValue": "43.4"}]},
            {"team": {"id": "20"}, "statistics": [{"name": "totalShots", "displayValue": "9"}, {"name": "shotsOnTarget", "displayValue": "2"}, {"name": "possessionPct", "displayValue": "56.6"}]},
        ]},
        "keyEvents": [
            {"scoringPlay": True, "team": {"id": "20"}, "clock": {"displayValue": "90'+7'"}},
            {"scoringPlay": True, "team": {"id": "10"}, "clock": {"displayValue": "4'"}},
            {"scoringPlay": False, "team": {"id": "10"}, "clock": {"displayValue": "30'"}},
        ],
    }

    def _partido(self, resultado):
        a = Equipo.objects.create(nombre="A", api_football_id=901)
        b = Equipo.objects.create(nombre="B", api_football_id=902)
        return Partido.objects.create(
            equipo_local=a, equipo_visitante=b, temporada="2024", liga=LIGA_PRINCIPAL,
            fecha_hora=datetime(2024, 3, 1, tzinfo=timezone.utc), estado=Partido.Estado.FINALIZADO,
            resultado=resultado, metricas_avanzadas={"espn_id": "55"},
        )

    def _guardar(self, partido):
        from unittest.mock import MagicMock, patch

        from data_ingestion.espn import guardar_estadisticas

        resp = MagicMock()
        resp.json.return_value = self.RESUMEN
        with patch("data_ingestion.espn.requests.get", return_value=resp):
            self.assertTrue(guardar_estadisticas(partido))
        partido.refresh_from_db()
        return partido.metricas_avanzadas

    def test_guarda_stats_por_lado_y_minutos(self):
        m = self._guardar(self._partido({"local": 1, "visitante": 1}))
        self.assertEqual(m["espn_stats"]["local"]["remates"], 12)
        self.assertEqual(m["espn_stats"]["visitante"]["remates_arco"], 2)
        self.assertEqual(m["goles_min"], [[4, "L"], [97, "V"]])

    def test_minutos_que_no_cuadran_con_el_marcador_no_se_guardan(self):
        m = self._guardar(self._partido({"local": 2, "visitante": 1}))
        self.assertIn("espn_stats", m)
        self.assertNotIn("goles_min", m)


class CuotasCierreTests(TestCase):
    def test_mediana_entre_casas_sin_cuotas_en_vivo(self):
        from data_ingestion.espn import cuotas_cierre

        def casa(nombre, l, e, v, over=None, under=None):
            return {
                "provider": {"name": nombre},
                "homeTeamOdds": {"moneyLine": l},
                "drawOdds": {"moneyLine": e},
                "awayTeamOdds": {"moneyLine": v},
                **({"overUnder": 2.5, "overOdds": over, "underOdds": under} if over else {}),
            }

        data = {"odds": [
            casa("Bet365", -110, 250.0, 320, 115.0, -150),
            casa("Unibet", 100, 240, 300),
            casa("Titanbets", -120, 260, 340),
            casa("ESPN BET - Live Odds", 900, 900, 900),
        ]}
        c = cuotas_cierre(data)
        self.assertEqual(c["casas"], 3)
        self.assertAlmostEqual(c["1X2"]["LOCAL"], 1.909, places=3)  # mediana de 1.909 / 2.0 / 1.833
        self.assertAlmostEqual(c["1X2"]["EMPATE"], 3.5)
        self.assertAlmostEqual(c["OU25"]["OVER"], 2.15)

    def test_sin_cuotas(self):
        from data_ingestion.espn import cuotas_cierre

        self.assertIsNone(cuotas_cierre({"odds": []}))


class CuotasAperturaTests(TestCase):
    @staticmethod
    def _formato_2024(nombre, l, e, v, over="-105", under="-130", total="2.5"):
        def ml(x):
            return {"open": {"moneyLine": {"american": x}}, "moneyLine": 999}

        return {
            "provider": {"name": nombre},
            "homeTeamOdds": ml(l),
            "awayTeamOdds": ml(v),
            "drawOdds": {"moneyLine": 999},
            "open": {
                "draw": {"american": e},
                "over": {"american": over},
                "under": {"american": under},
                "total": {"american": total},
            },
        }

    def test_formato_open_2023_2025_mediana_y_sin_live(self):
        from data_ingestion.espn import cuotas_apertura

        data = {"odds": [
            self._formato_2024("ESPN BET", "-115", "+220", "+270"),
            self._formato_2024("Unibet", "+100", "+240", "+300", total="2.25"),
            self._formato_2024("Caesars", "-120", "+230", "+280"),
            self._formato_2024("ESPN BET - Live Odds", "+5000", "+5000", "+5000"),
        ]}
        c = cuotas_apertura(data)
        self.assertEqual(c["casas"], 3)
        self.assertAlmostEqual(c["1X2"]["LOCAL"], 1.87, places=3)  # mediana de 1.87 / 2.0 / 1.833
        self.assertAlmostEqual(c["1X2"]["EMPATE"], 3.3)
        self.assertAlmostEqual(c["1X2"]["VISITANTE"], 3.8)
        # Unibet abrió con línea 2.25: no cuenta para el OU 2.5.
        self.assertAlmostEqual(c["OU25"]["OVER"], 1.952, places=3)

    def test_formato_draftkings_2026(self):
        from data_ingestion.espn import cuotas_apertura

        data = {"odds": [{
            "provider": {"name": "DraftKings"},
            "homeTeamOdds": {"moneyLine": 290},
            "moneyline": {
                "home": {"open": {"odds": "+265"}, "close": {"odds": "+290"}},
                "away": {"open": {"odds": "-105"}, "close": {"odds": "-105"}},
                "draw": {"open": {"odds": "+235"}, "close": {"odds": "+235"}},
            },
            "total": {
                "over": {"open": {"line": "o2.5", "odds": "-105"}},
                "under": {"open": {"line": "u2.5", "odds": "-140"}},
            },
        }]}
        c = cuotas_apertura(data)
        self.assertEqual(c["1X2"], {"LOCAL": 3.65, "EMPATE": 3.35, "VISITANTE": 1.952})
        self.assertAlmostEqual(c["OU25"]["UNDER"], 1.714, places=3)

    def test_sin_apertura_2022(self):
        from data_ingestion.espn import cuotas_apertura

        solo_cierre = {"provider": {"name": "Bet365"}, "homeTeamOdds": {"moneyLine": -110},
                       "drawOdds": {"moneyLine": 250}, "awayTeamOdds": {"moneyLine": 320},
                       "current": {"draw": {"american": "+250"}}}
        self.assertIsNone(cuotas_apertura({"odds": [solo_cierre]}))
