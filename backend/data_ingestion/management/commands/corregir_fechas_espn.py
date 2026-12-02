"""
Pone la fecha REAL (según ESPN) a los partidos de liga de temporadas
importadas desde Excel, que llegaron sin fecha y quedaron con una fecha
sintética por jornada (2022, 2023 y 2025: ~30 días distintos para 240
partidos). El modelo pondera por recencia (vida media de 180 días), así que
la fecha importa. Ver GUIA_ARREGLOS_VALUEBET.md, arreglo 13.

Solo corrige partidos que ya existen (mismo local, visitante, liga y
temporada; en liga cada cruce se juega una vez por temporada) y además exige
que el marcador coincida -- nunca crea partidos ni toca resultados.

    python manage.py corregir_fechas_espn --temporadas 2022 2023 2025 --simular
    python manage.py corregir_fechas_espn --temporadas 2022 2023 2025
"""

from datetime import datetime

import requests
from django.core.management.base import BaseCommand
from django.utils import timezone

from data_ingestion.equipos import Resolver
from data_ingestion.espn import LIGA_PRINCIPAL, _estado, _get
from db_models.models import Partido


class Command(BaseCommand):
    help = "Corrige la fecha de partidos históricos de liga con el calendario de ESPN (sin crear ni tocar resultados)."

    def add_arguments(self, parser):
        parser.add_argument("--temporadas", nargs="+", default=["2022", "2023", "2025"])
        parser.add_argument("--simular", action="store_true", help="Solo informa, no guarda nada.")

    def handle(self, *args, temporadas, simular, **options):
        resolver = Resolver()
        for temporada in temporadas:
            self._temporada(temporada, resolver, simular)

    def _temporada(self, temporada: str, resolver: Resolver, simular: bool):
        try:
            data = _get("chi.1", f"{temporada}0315")
        except requests.RequestException as exc:
            self.stderr.write(f"{temporada}: ESPN no respondió ({exc})")
            return
        dias = sorted(
            {
                datetime.fromisoformat(c.replace("Z", "+00:00")).strftime("%Y%m%d")
                for c in (data.get("leagues") or [{}])[0].get("calendar", [])
                if isinstance(c, str) and c.startswith(temporada)
            }
        )
        partidos = {
            (p.equipo_local_id, p.equipo_visitante_id): p
            for p in Partido.objects.filter(liga=LIGA_PRINCIPAL, temporada=temporada).only(
                "id", "equipo_local_id", "equipo_visitante_id", "fecha_hora", "resultado", "metricas_avanzadas"
            )
        }
        st = {"eventos": 0, "corregidos": 0, "ya_ok": 0, "sin_equipo": set(), "sin_partido": [], "marcador_distinto": []}
        vistos = set()
        for dia in dias:
            try:
                eventos = _get("chi.1", dia).get("events", [])
            except requests.RequestException as exc:
                self.stderr.write(f"  {dia}: {exc}")
                continue
            for ev in eventos:
                if str(ev.get("season", {}).get("year")) != temporada or ev["id"] in vistos:
                    continue
                vistos.add(ev["id"])
                comp = ev["competitions"][0]
                lados = {c["homeAway"]: c for c in comp["competitors"]}
                if _estado(ev.get("status", {})) != Partido.Estado.FINALIZADO or len(lados) != 2:
                    continue
                st["eventos"] += 1
                local = resolver.equipo(lados["home"]["team"]["displayName"])
                visita = resolver.equipo(lados["away"]["team"]["displayName"])
                if local is None or visita is None:
                    st["sin_equipo"].update(
                        n["team"]["displayName"] for n, e in ((lados["home"], local), (lados["away"], visita)) if e is None
                    )
                    continue
                partido = partidos.get((local.id, visita.id))
                if partido is None:
                    st["sin_partido"].append(ev["name"])
                    continue
                marcador = (int(lados["home"].get("score") or 0), int(lados["away"].get("score") or 0))
                if (partido.resultado.get("local"), partido.resultado.get("visitante")) != marcador:
                    st["marcador_distinto"].append(f"{ev['name']} ESPN {marcador} vs base {partido.resultado}")
                    continue
                fecha = datetime.fromisoformat(ev["date"].replace("Z", "+00:00"))
                if partido.fecha_hora == fecha and partido.metricas_avanzadas.get("espn_id") == ev["id"]:
                    st["ya_ok"] += 1
                    continue
                st["corregidos"] += 1
                if not simular:
                    metricas = {
                        **partido.metricas_avanzadas,
                        "espn_id": ev["id"],
                        "fecha_origen": "espn",
                        "fecha_sintetica": partido.metricas_avanzadas.get("fecha_sintetica") or partido.fecha_hora.isoformat(),
                    }
                    Partido.objects.filter(pk=partido.pk).update(
                        fecha_hora=fecha, metricas_avanzadas=metricas, actualizado_en=timezone.now()
                    )
        self.stdout.write(
            f"{temporada}: {len(dias)} días de calendario, {st['eventos']} partidos ESPN, "
            f"{st['corregidos']} {'a corregir' if simular else 'corregidos'}, {st['ya_ok']} ya estaban bien, "
            f"{len(st['sin_partido'])} sin partido en la base, {len(st['marcador_distinto'])} con marcador distinto"
        )
        if st["sin_equipo"]:
            self.stdout.write(f"   equipos sin resolver: {sorted(st['sin_equipo'])}")
        for x in st["sin_partido"][:8]:
            self.stdout.write(f"   sin partido: {x}")
        for x in st["marcador_distinto"][:8]:
            self.stdout.write(f"   marcador distinto: {x}")
