"""
Reconstruye una base de datos nueva y vacía a partir de un respaldo (dumpdata
JSON) + las fuentes públicas (ESPN, Wikipedia):

  1. migra y carga el respaldo (bulk, pocas idas y vueltas de red);
  2. sincroniza con ESPN toda la liga de la temporada y la Copa Chile (sep-dic);
  3. corrige el duplicado conocido de la carga manual (Concepción–O'Higgins, 2-feb-2026);
  4. tablas de posiciones + escudos;
  5. backtest y curvas de calibración del modelo vigente;
  6. proyecciones, historial de aciertos de la temporada y fotos de los próximos partidos.

Uso:  python manage.py reconstruir_base respaldo.json
Se creó tras el bloqueo de Neon por cuota (nov-2026). Es idempotente por pasos
salvo la carga del respaldo, que borra las filas existentes de cada modelo.
"""

import io
from datetime import date, timedelta

from django.core import serializers
from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.db import connection, transaction
from django.utils import timezone


class Command(BaseCommand):
    help = "Reconstruye una base nueva desde un respaldo JSON + ESPN/Wikipedia."

    def add_arguments(self, parser):
        parser.add_argument("respaldo", help="Archivo de dumpdata (JSON)")
        parser.add_argument("--sin-backtest", action="store_true", help="Omite el backtest/calibración (~8 min)")

    def _paso(self, texto):
        self.stdout.write(self.style.MIGRATE_HEADING(f"\n== {texto}"))

    def handle(self, respaldo, sin_backtest=False, **opts):
        self._paso("1/6 Migraciones y carga del respaldo")
        call_command("migrate", interactive=False, verbosity=0)
        self._cargar_respaldo(respaldo)

        self._paso("2/6 ESPN: liga completa + Copa Chile")
        from data_ingestion.espn import sincronizar, sincronizar_liga

        self.stdout.write(f"liga: {sincronizar_liga()}")
        inicio = date(timezone.localdate().year, 9, 1)
        fechas = [inicio + timedelta(days=i) for i in range(122)]
        self.stdout.write(f"copa: {sincronizar('chi.copa_chi', fechas)}")

        self._paso("3/6 Duplicado conocido de la carga manual")
        self._borrar_duplicado()

        self._paso("4/6 Tablas de posiciones y escudos")
        from data_ingestion.tablas import actualizar_tablas

        self.stdout.write(str(actualizar_tablas()))

        if not sin_backtest:
            self._paso("5/6 Backtest + calibración")
            call_command("backtest_modelo", "--guardar-calibracion", stdout=io.StringIO())
            self.stdout.write("calibración guardada")

        self._paso("6/6 Proyecciones, historial de aciertos y avisos")
        from ml_models.pronosticos import reconstruir_temporada, registrar_proximos
        from ml_models.tasks import project_xg_for_upcoming_matches

        self.stdout.write(f"xG proyectados: {project_xg_for_upcoming_matches(hours_ahead=24 * 21)}")
        self.stdout.write(f"reconstruidos: {reconstruir_temporada(str(timezone.localdate().year))}")
        self.stdout.write(f"registrados: {registrar_proximos()}")
        self.stdout.write(self.style.SUCCESS("\nListo: base reconstruida."))

    def _cargar_respaldo(self, ruta):
        with open(ruta, encoding="utf-8") as f:
            objetos = list(serializers.deserialize("json", f, handle_forward_references=True))
        por_modelo: dict = {}
        for o in objetos:
            por_modelo.setdefault(o.object.__class__, []).append(o)
        with transaction.atomic():
            for modelo, items in por_modelo.items():
                modelo.objects.all().delete()
                modelo.objects.bulk_create([i.object for i in items], batch_size=500)
                for i in items:
                    for campo, valores in (i.m2m_data or {}).items():
                        getattr(i.object, campo).set(valores)
                self.stdout.write(f"  {modelo._meta.label}: {len(items)}")
            salida = io.StringIO()
            apps = sorted({m._meta.app_label for m in por_modelo})
            call_command("sqlsequencereset", *apps, stdout=salida, no_color=True)
            with connection.cursor() as c:
                c.execute(salida.getvalue())

    def _borrar_duplicado(self):
        """La carga manual registró Concepción–O'Higgins del 2-feb con el local invertido."""
        from db_models.models import Partido

        qs = Partido.objects.filter(
            equipo_local__nombre="Concepción",
            equipo_visitante__nombre="O'Higgins",
            fecha_hora__date=date(2026, 2, 2),
            api_football_id__isnull=True,
            metricas_avanzadas__espn_id__isnull=True,
        )
        n, _ = qs.delete()
        self.stdout.write(f"borrados: {n}")
