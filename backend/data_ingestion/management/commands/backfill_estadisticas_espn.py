"""
Descarga de ESPN (gratis) remates, posesión, córners, etc. y los minutos de
gol de todos los partidos terminados que todavía no los tienen. Reemplaza el
backfill por api-football de GUIA_ARREGLOS_VALUEBET.md (arreglos 10-12).

    python manage.py backfill_estadisticas_espn
"""

import time

from django.core.management.base import BaseCommand
from django.db import connection

from data_ingestion.espn import guardar_estadisticas, partidos_sin_estadisticas


class Command(BaseCommand):
    help = "Estadísticas por partido y minutos de gol desde ESPN para los partidos terminados que no las tienen."

    def add_arguments(self, parser):
        parser.add_argument(
            "--cuotas", action="store_true", help="Rehace los partidos que todavía no tienen cuotas_cierre."
        )
        parser.add_argument(
            "--apertura",
            action="store_true",
            help="Rehace los partidos desde 2023 que no tienen cuotas_apertura (ESPN no las trae para 2022).",
        )
        parser.add_argument("--pausa", type=float, default=0.2, help="Segundos entre consultas (cortesía con ESPN).")

    def handle(self, *args, pausa, cuotas, apertura, **options):
        if apertura:
            pendientes = list(partidos_sin_estadisticas("cuotas_apertura").filter(fecha_hora__year__gte=2023))
        else:
            pendientes = list(partidos_sin_estadisticas("cuotas_cierre" if cuotas else "espn_stats"))
        self.stdout.write(f"{len(pendientes)} partidos sin estadísticas")
        ok = sin = err = 0
        for i, partido in enumerate(pendientes, 1):
            try:
                if guardar_estadisticas(partido):
                    ok += 1
                else:
                    sin += 1
            except Exception as exc:  # noqa: BLE001
                err += 1
                self.stderr.write(f"  {partido.pk}: {exc}")
                # Si se cortó la conexión a la base (internet), la próxima consulta reconecta.
                connection.close()
                time.sleep(5)
            if i % 100 == 0:
                self.stdout.write(f"  {i}/{len(pendientes)} (ok {ok}, sin datos {sin}, errores {err})")
            time.sleep(pausa)
        self.stdout.write(f"Listo: {ok} con estadísticas, {sin} sin datos en ESPN, {err} errores")
