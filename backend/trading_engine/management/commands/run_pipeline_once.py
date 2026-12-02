from django.conf import settings
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = (
        "Corre todo el pipeline una vez de forma sincrónica (sin necesitar Redis "
        "ni un worker de Celery corriendo): sincroniza fixtures, cuotas, proyecta "
        "xG y genera recomendaciones de apuestas de valor (no ejecuta nada, ver "
        "trading_engine/scanner.py). Útil para desarrollo local rápido; en "
        "producción esto lo hace el beat schedule de Celery (ver core/celery.py)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--hours-ahead",
            type=int,
            default=24,
            help="Ventana de partidos a considerar para cuotas/xG/escaneo (default: 24h).",
        )

    def handle(self, *args, **options):
        # Evita depender de un broker: .delay() se ejecuta en el mismo proceso.
        from core.celery import app as celery_app

        celery_app.conf.task_always_eager = True

        from data_ingestion.tasks import fetch_upcoming_fixtures, refresh_odds_for_live_window
        from ml_models.tasks import project_xg_for_upcoming_matches, reconciliar_analisis
        from trading_engine.tasks import generar_combinadas_pendientes, scan_market_odds

        horas = options["hours_ahead"]

        # api-football es opcional: ESPN ya cubre fixtures, resultados y cuotas. Si
        # la cuenta falla (cuota agotada, suspendida, sin key) el resto sigue igual.
        total_fixtures = 0
        try:
            for league_id in settings.WATCHED_LEAGUES:
                total_fixtures += fetch_upcoming_fixtures(league_id=league_id)
            self.stdout.write(f"Fixtures api-football: {total_fixtures}")
        except Exception as exc:  # noqa: BLE001
            self.stderr.write(f"api-football no disponible (se sigue con ESPN): {exc}")

        # ESPN rellena resultados/fixtures que api-football (ventana +-1 día) no ve.
        from data_ingestion.espn import sincronizar_reciente

        try:
            self.stdout.write(f"Resultados ESPN: {sincronizar_reciente()}")
        except Exception as exc:  # noqa: BLE001 -- ESPN caído no debe frenar el resto
            self.stderr.write(f"ESPN no disponible: {exc}")

        from data_ingestion.espn import completar_estadisticas

        try:
            self.stdout.write(f"Estadísticas ESPN (remates, minutos de gol): {completar_estadisticas()}")
        except Exception as exc:  # noqa: BLE001
            self.stderr.write(f"Estadísticas ESPN no disponibles: {exc}")

        try:
            refresh_odds_for_live_window(minutes_ahead=horas * 60)
            self.stdout.write("Cuotas api-football actualizadas")
        except Exception as exc:  # noqa: BLE001
            self.stderr.write(f"Cuotas api-football no disponibles (se usan las de ESPN): {exc}")

        # La proyección es local (sin API): se calcula para 2 semanas, así la
        # página de Pronósticos muestra la fecha completa y no solo las próximas 24h.
        actualizados = project_xg_for_upcoming_matches(hours_ahead=max(horas, 24 * 21))
        self.stdout.write(f"xG proyectado para {actualizados} partido(s) (0 es normal si aún no hay historial)")

        operaciones = scan_market_odds(minutes_ahead=horas * 60)
        self.stdout.write(self.style.SUCCESS(f"Recomendaciones nuevas generadas: {operaciones}"))

        combinadas = generar_combinadas_pendientes(horas_adelante=horas)
        self.stdout.write(f"Combinadas generadas: {combinadas}")

        resueltos = reconciliar_analisis()
        self.stdout.write(f"Análisis reconciliados con resultado real: {resueltos}")

        from trading_engine.combinador import resolver_combinadas_aceptadas

        self.stdout.write(f"Combinadas resueltas: {resolver_combinadas_aceptadas()}")

        from trading_engine.apuestas_manuales import resolver_operaciones_aceptadas

        self.stdout.write(f"Apuestas simples resueltas: {resolver_operaciones_aceptadas()}")

        from data_ingestion.tablas import actualizar_tablas

        tablas = actualizar_tablas()
        self.stdout.write("Tablas de posiciones: " + ", ".join(f"{k}={v}" for k, v in tablas.items()))

        # Historial de aciertos: foto de los próximos partidos + evaluar los jugados.
        from ml_models.pronosticos import evaluar_registrados, registrar_proximos

        self.stdout.write(f"Pronósticos registrados: {registrar_proximos()} · evaluados: {evaluar_registrados()}")

        from trading_engine.notificaciones import (
            avisar_pronosticos_seguros,
            avisar_resultados_de_fecha,
            avisar_value_bets,
        )

        self.stdout.write(
            f"Notificaciones: seguros={avisar_pronosticos_seguros()} value_bets={avisar_value_bets()} "
            f"fechas={avisar_resultados_de_fecha()}"
        )
