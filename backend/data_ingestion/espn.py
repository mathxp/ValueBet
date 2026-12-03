"""
Resultados, fixtures y cuotas desde la API pública de ESPN (gratis, sin key).

- Liga de Primera (chi.1) y Copa Chile (chi.copa_chi).
- api-football (plan gratuito) solo deja ver partidos de ayer/hoy/mañana y
  tiene 100 consultas diarias; ESPN no tiene esas restricciones, así que es la
  fuente principal de fixtures/resultados.
- Cuotas: ESPN publica las de DraftKings (1X2 y más/menos goles, apertura y
  cierre) también para partidos ya jugados, lo que da historial de cuotas
  para backtesting de rentabilidad.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from decimal import Decimal

import requests
from django.utils import timezone

from data_ingestion.equipos import Resolver
from db_models.models import HistorialCuotas, Partido

logger = logging.getLogger(__name__)

SCOREBOARD = "https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/scoreboard"
HEADERS = {"User-Agent": "ValueBet-results/1.0 (personal, non-commercial)"}
ORIGEN_CUOTAS = "DraftKings (ESPN)"

LIGA_PRINCIPAL = "Primera División"
COMPETICIONES = {
    "chi.1": LIGA_PRINCIPAL,
    "chi.copa_chi": "Copa Chile",
}

_ESTADOS = {
    "STATUS_POSTPONED": Partido.Estado.POSPUESTO,
    "STATUS_CANCELED": Partido.Estado.CANCELADO,
    "STATUS_ABANDONED": Partido.Estado.CANCELADO,
}

_RONDAS = {
    "group-stage": "Fase de grupos",
    "round-of-32": "Dieciseisavos",
    "round-of-16": "Octavos de final",
    "quarterfinals": "Cuartos de final",
    "semifinals": "Semifinal",
    "final": "Final",
}
_PIERNAS = {"1st Leg": "ida", "2nd Leg": "vuelta"}


def _get(slug: str, fecha: str) -> dict:
    resp = requests.get(
        SCOREBOARD.format(slug=slug), params={"dates": fecha, "limit": 100}, headers=HEADERS, timeout=20
    )
    resp.raise_for_status()
    return resp.json()


def _estado(status: dict) -> str:
    tipo = status.get("type", {})
    if tipo.get("name") in _ESTADOS:
        return _ESTADOS[tipo["name"]]
    if tipo.get("state") == "post" and tipo.get("completed"):
        return Partido.Estado.FINALIZADO
    if tipo.get("state") == "in":
        return Partido.Estado.EN_VIVO
    return Partido.Estado.PROGRAMADO


def _americana_a_decimal(valor) -> Decimal | None:
    """'+285' -> 3.85 ; '-120' -> 1.833. None si no es una cuota válida."""
    try:
        v = int(float(str(valor).replace("+", "")))  # ESPN manda "+285", -120 o 240.0
    except (TypeError, ValueError):
        return None
    if v == 0:
        return None
    dec = 1 + (v / 100 if v > 0 else 100 / abs(v))
    return Decimal(str(round(dec, 3)))


def fechas_liga() -> list[date]:
    """Días con partidos de la temporada de liga, según el calendario de ESPN."""
    data = _get("chi.1", timezone.localdate().strftime("%Y%m%d"))
    calendario = (data.get("leagues") or [{}])[0].get("calendar", [])
    fechas = set()
    for c in calendario:
        if isinstance(c, str):
            fechas.add(datetime.fromisoformat(c.replace("Z", "+00:00")).date())
    return sorted(fechas)


def sincronizar(slug: str, fechas: list[date], resolver: Resolver | None = None) -> dict:
    resolver = resolver or Resolver()
    stats = {"fechas": len(fechas), "creados": 0, "actualizados": 0, "cuotas": 0, "sin_equipo": set()}
    for fecha in fechas:
        try:
            eventos = _get(slug, fecha.strftime("%Y%m%d")).get("events", [])
        except requests.RequestException as exc:
            logger.warning("ESPN %s %s: %s", slug, fecha, exc)
            continue
        for evento in eventos:
            _sincronizar_evento(evento, COMPETICIONES[slug], resolver, stats)
    stats["sin_equipo"] = sorted(stats["sin_equipo"])
    return stats


def sincronizar_liga(desde: date | None = None, hasta: date | None = None) -> dict:
    """Liga completa (o un rango) según el calendario de ESPN."""
    fechas = [f for f in fechas_liga() if (not desde or f >= desde) and (not hasta or f <= hasta)]
    return sincronizar("chi.1", fechas)


def sincronizar_reciente() -> dict:
    """Pipeline horario: liga (calendario, -5/+21 días) y Copa Chile (día a día, -3/+21)."""
    hoy = timezone.localdate()
    resolver = Resolver()
    liga = [f for f in fechas_liga() if hoy - timedelta(days=5) <= f <= hoy + timedelta(days=21)]
    copa = [hoy + timedelta(days=d) for d in range(-3, 22)]
    return {
        "liga": sincronizar("chi.1", liga, resolver),
        "copa_chile": sincronizar("chi.copa_chi", copa, resolver),
    }


def _ronda(evento: dict, comp: dict, liga: str) -> str:
    if liga == LIGA_PRINCIPAL:
        return ""
    slug = (evento.get("season") or {}).get("slug", "")
    ronda = _RONDAS.get(slug, slug.replace("-", " ").capitalize())
    pierna = {1: "ida", 2: "vuelta"}.get((comp.get("leg") or {}).get("value"))
    if pierna is None:
        pierna = next(
            (v for n in comp.get("notes", []) for k, v in _PIERNAS.items() if (n.get("headline") or "").startswith(k)),
            None,
        )
    return f"{ronda} · {pierna}" if pierna else ronda


def _buscar_partido(evento_id: str, local, visita, liga: str, temporada: str, fecha_hora: datetime):
    partido = Partido.objects.filter(metricas_avanzadas__espn_id=evento_id).first()
    if partido:
        return partido
    qs = Partido.objects.filter(equipo_local=local, equipo_visitante=visita, liga=liga, temporada=temporada)
    if liga == LIGA_PRINCIPAL:
        # Ida y vuelta: cada (local, visitante) se juega una sola vez por temporada de liga.
        return qs.order_by("-fecha_hora").first()
    # Copas: el mismo cruce puede repetirse (grupos + eliminatoria) -> por cercanía de fecha.
    return qs.filter(
        fecha_hora__range=(fecha_hora - timedelta(days=4), fecha_hora + timedelta(days=4))
    ).first()


def _sincronizar_evento(evento: dict, liga: str, resolver: Resolver, stats: dict) -> None:
    comp = evento["competitions"][0]
    lados = {c["homeAway"]: c for c in comp["competitors"]}
    if "home" not in lados or "away" not in lados:
        return

    equipos = {}
    for lado, c in lados.items():
        nombre = c["team"]["displayName"]
        resolver.guardar_logo(nombre, c["team"].get("logo", ""))
        equipos[lado] = resolver.equipo(nombre)
        if equipos[lado] is None:
            stats["sin_equipo"].add(nombre)
    if None in equipos.values():
        return

    temporada = str(evento.get("season", {}).get("year") or timezone.localdate().year)
    fecha_hora = datetime.fromisoformat(evento["date"].replace("Z", "+00:00"))
    estado = _estado(evento.get("status", {}))
    evento_id = str(evento.get("id"))

    partido = _buscar_partido(evento_id, equipos["home"], equipos["away"], liga, temporada, fecha_hora)
    cambios = {"fecha_hora": fecha_hora, "estado": estado}
    if estado == Partido.Estado.FINALIZADO:
        cambios["resultado"] = {
            **(partido.resultado if partido else {}),
            "local": int(lados["home"].get("score") or 0),
            "visitante": int(lados["away"].get("score") or 0),
        }
    metricas_extra = {"espn_id": evento_id}
    ronda = _ronda(evento, comp, liga)
    if ronda:
        metricas_extra["ronda"] = ronda

    if partido is None:
        partido = Partido.objects.create(
            equipo_local=equipos["home"],
            equipo_visitante=equipos["away"],
            liga=liga,
            temporada=temporada,
            metricas_avanzadas=metricas_extra,
            **cambios,
        )
        stats["creados"] += 1
    else:
        metricas = dict(partido.metricas_avanzadas)
        cambia_metricas = any(metricas.get(k) != v for k, v in metricas_extra.items())
        if cambia_metricas or any(getattr(partido, k) != v for k, v in cambios.items()):
            for k, v in cambios.items():
                setattr(partido, k, v)
            metricas.update(metricas_extra)
            partido.metricas_avanzadas = metricas
            partido.save(update_fields=[*cambios.keys(), "metricas_avanzadas", "actualizado_en"])
            stats["actualizados"] += 1

    stats["cuotas"] += _guardar_cuotas(partido, comp)


def _guardar_cuotas(partido: Partido, comp: dict) -> int:
    """
    Guarda las cuotas de DraftKings que trae ESPN. Antes del partido se usa
    la cuota vigente ("close" = última publicada); un partido ya terminado
    solo se completa si nunca se guardó, con el registro fechado 1 h antes
    del inicio para que el backtest la trate como cuota previa al partido.
    """
    odds = (comp.get("odds") or [None])[0]
    if not odds:
        return 0

    cuotas: list[tuple[str, str, Decimal]] = []
    ml = odds.get("moneyline") or {}
    for lado, seleccion in (("home", "LOCAL"), ("draw", "EMPATE"), ("away", "VISITANTE")):
        valor = ((ml.get(lado) or {}).get("close") or {}).get("odds")
        dec = _americana_a_decimal(valor)
        if dec:
            cuotas.append(("1X2", seleccion, dec))
    linea = odds.get("overUnder")
    total = odds.get("total") or {}
    if linea is not None and float(linea) % 1 == 0.5:
        for lado, seleccion in (("over", "OVER"), ("under", "UNDER")):
            dec = _americana_a_decimal(((total.get(lado) or {}).get("close") or {}).get("odds"))
            if dec:
                cuotas.append((f"OVER_UNDER_{float(linea)}", seleccion, dec))
    if not cuotas:
        return 0

    ya_jugado = partido.estado in (Partido.Estado.FINALIZADO, Partido.Estado.EN_VIVO)
    existentes = HistorialCuotas.objects.filter(partido=partido, origen=ORIGEN_CUOTAS)
    if ya_jugado and existentes.exists():
        return 0

    nuevas = 0
    for mercado, seleccion, dec in cuotas:
        ultima = existentes.filter(mercado=mercado, seleccion=seleccion).order_by("-capturado_en").first()
        if ultima and ultima.cuota_back == dec:
            continue
        h = HistorialCuotas.objects.create(
            partido=partido, origen=ORIGEN_CUOTAS, mercado=mercado, seleccion=seleccion, cuota_back=dec
        )
        if ya_jugado:
            HistorialCuotas.objects.filter(pk=h.pk).update(capturado_en=partido.fecha_hora - timedelta(hours=1))
        nuevas += 1
    return nuevas


# --------------------------------------------------------------------------
# Estadísticas por partido (remates, posesión, córners...) y minutos de gol.
# Endpoint "summary" de ESPN: disponible también para temporadas pasadas
# (verificado 2022-2026), reemplaza a fetch_match_statistics de api-football
# (cuenta suspendida). Se guardan en Partido.metricas_avanzadas:
#   espn_stats = {"local": {...}, "visitante": {...}}
#   goles_min  = [[minuto, "L"|"V"], ...]  (solo si cuadra con el marcador)
# --------------------------------------------------------------------------
SUMMARY = "https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/summary"
SLUG_POR_LIGA = {v: k for k, v in COMPETICIONES.items()}
STATS_ESPN = {
    "totalShots": "remates",
    "shotsOnTarget": "remates_arco",
    "blockedShots": "remates_bloqueados",
    "possessionPct": "posesion",
    "wonCorners": "corners",
    "saves": "atajadas",
    "foulsCommitted": "faltas",
    "yellowCards": "amarillas",
    "redCards": "rojas",
    "offsides": "offsides",
    "penaltyKickGoals": "goles_penal",
}


def _minuto(clock: dict) -> int | None:
    """"45'+2'" -> 47 ; "84'" -> 84."""
    texto = (clock or {}).get("displayValue") or ""
    numeros = [int(x) for x in texto.replace("'", " ").replace("+", " ").split() if x.isdigit()]
    return sum(numeros) if numeros else None


def estadisticas_partido(espn_id: str, liga: str) -> dict | None:
    """{'espn_stats': ..., 'goles_min': ...} o None si ESPN no tiene estadísticas del partido."""
    resp = requests.get(
        SUMMARY.format(slug=SLUG_POR_LIGA.get(liga, "chi.1")), params={"event": espn_id}, headers=HEADERS, timeout=20
    )
    resp.raise_for_status()
    data = resp.json()
    lados = {}
    for comp in (data.get("header", {}).get("competitions") or [{}])[0].get("competitors", []):
        lados[str(comp["team"]["id"])] = "local" if comp.get("homeAway") == "home" else "visitante"
    stats = {}
    for t in data.get("boxscore", {}).get("teams", []):
        lado = lados.get(str(t.get("team", {}).get("id")))
        valores = {}
        for s in t.get("statistics", []):
            if s.get("name") in STATS_ESPN:
                try:
                    valores[STATS_ESPN[s["name"]]] = float(s.get("displayValue"))
                except (TypeError, ValueError):
                    pass
        if lado and valores:
            stats[lado] = valores
    if len(stats) != 2:
        return None
    goles = []
    for k in data.get("keyEvents", []):
        if not k.get("scoringPlay"):
            continue
        lado = lados.get(str((k.get("team") or {}).get("id")))
        minuto = _minuto(k.get("clock"))
        if lado and minuto is not None:
            goles.append([minuto, "L" if lado == "local" else "V"])
    return {
        "espn_stats": stats,
        "goles_min": sorted(goles),
        "cuotas_cierre": cuotas_cierre(data),
        "cuotas_apertura": cuotas_apertura(data),
    }


def cuotas_cierre(data: dict) -> dict | None:
    """
    Mediana entre casas de la cuota de cierre (antes del pitazo) de 1X2 y de
    más/menos 2.5 goles, desde el bloque "odds" del summary de ESPN (Bet365,
    ESPN BET, DraftKings, Unibet... según la temporada). Se excluyen las
    cuotas en vivo ("Live Odds"): son de partido empezado (leakage).
    """
    l, e, v, over, under = [], [], [], [], []
    for o in data.get("odds") or []:
        if "live" in ((o.get("provider") or {}).get("name") or "").lower():
            continue
        trio = [
            _americana_a_decimal((o.get("homeTeamOdds") or {}).get("moneyLine")),
            _americana_a_decimal((o.get("drawOdds") or {}).get("moneyLine")),
            _americana_a_decimal((o.get("awayTeamOdds") or {}).get("moneyLine")),
        ]
        if all(trio):
            l.append(float(trio[0]))
            e.append(float(trio[1]))
            v.append(float(trio[2]))
        if o.get("overUnder") == 2.5:
            ov, un = _americana_a_decimal(o.get("overOdds")), _americana_a_decimal(o.get("underOdds"))
            if ov and un:
                over.append(float(ov))
                under.append(float(un))
    return _medianas(l, e, v, over, under)


def _medianas(l, e, v, over, under) -> dict | None:
    from statistics import median

    if not l:
        return None
    resultado = {"1X2": {"LOCAL": median(l), "EMPATE": median(e), "VISITANTE": median(v)}, "casas": len(l)}
    if over:
        resultado["OU25"] = {"OVER": median(over), "UNDER": median(under)}
    return resultado


def _apertura_casa(o: dict) -> tuple[list, list]:
    """
    ([local, empate, visita], [over, under]) de apertura de una casa, en
    decimal; listas vacías si la casa no los trae. ESPN usa dos formatos:
      2023-2025 (ESPN BET, Caesars...): homeTeamOdds.open.moneyLine.american,
        open.draw / open.over / open.under / open.total (línea) en el bloque.
      2026 (DraftKings): moneyline.{home,draw,away}.open.odds y
        total.{over,under}.open = {"line": "o2.5", "odds": "-105"}.
    """
    am = _americana_a_decimal
    top = o.get("open") or {}
    trio = [
        am(((o.get("homeTeamOdds") or {}).get("open") or {}).get("moneyLine", {}).get("american")),
        am((top.get("draw") or {}).get("american")),
        am(((o.get("awayTeamOdds") or {}).get("open") or {}).get("moneyLine", {}).get("american")),
    ]
    ou = []
    if (top.get("total") or {}).get("american") == "2.5":
        ou = [am((top.get("over") or {}).get("american")), am((top.get("under") or {}).get("american"))]
    if not all(trio):
        ml = o.get("moneyline") or {}
        trio = [am(((ml.get(k) or {}).get("open") or {}).get("odds")) for k in ("home", "draw", "away")]
    if not ou or not all(ou):
        tot = o.get("total") or {}
        ov, un = ((tot.get("over") or {}).get("open") or {}), ((tot.get("under") or {}).get("open") or {})
        ou = [am(ov.get("odds")), am(un.get("odds"))] if ov.get("line") == "o2.5" and un.get("line") == "u2.5" else []
    return ([float(x) for x in trio] if all(trio) else [], [float(x) for x in ou] if ou and all(ou) else [])


def cuotas_apertura(data: dict) -> dict | None:
    """
    Igual que cuotas_cierre pero con la primera cuota publicada por cada casa
    (bloques "open" del summary). ESPN la trae desde fines de 2023; 2022 no.
    """
    l, e, v, over, under = [], [], [], [], []
    for o in data.get("odds") or []:
        if "live" in ((o.get("provider") or {}).get("name") or "").lower():
            continue
        trio, ou = _apertura_casa(o)
        if trio:
            l.append(trio[0])
            e.append(trio[1])
            v.append(trio[2])
        if ou:
            over.append(ou[0])
            under.append(ou[1])
    return _medianas(l, e, v, over, under)


def guardar_estadisticas(partido: Partido) -> bool:
    espn_id = partido.metricas_avanzadas.get("espn_id")
    if not espn_id:
        return False
    datos = estadisticas_partido(espn_id, partido.liga)
    if datos is None:
        return False
    metricas = dict(partido.metricas_avanzadas)
    metricas["espn_stats"] = datos["espn_stats"]
    for clave in ("cuotas_cierre", "cuotas_apertura"):
        if datos.get(clave):
            metricas[clave] = datos[clave]
    # Los minutos solo se guardan si cuadran con el marcador (autogoles mal atribuidos, etc.).
    marcador = (partido.resultado.get("local"), partido.resultado.get("visitante"))
    conteo = (sum(g[1] == "L" for g in datos["goles_min"]), sum(g[1] == "V" for g in datos["goles_min"]))
    if conteo == marcador:
        metricas["goles_min"] = datos["goles_min"]
    else:
        metricas.pop("goles_min", None)
    # actualizado_en cambia la huella del historial -> el modelo se reajusta con los remates.
    Partido.objects.filter(pk=partido.pk).update(metricas_avanzadas=metricas, actualizado_en=timezone.now())
    return True


def partidos_sin_estadisticas(clave: str = "espn_stats"):
    return (
        Partido.objects.filter(estado=Partido.Estado.FINALIZADO, metricas_avanzadas__has_key="espn_id")
        .exclude(metricas_avanzadas__has_key=clave)
        .only("id", "liga", "resultado", "metricas_avanzadas")
        .order_by("-fecha_hora")
    )


def completar_estadisticas(limite: int | None = 40) -> dict:
    """Pipeline horario: estadísticas de los partidos terminados que todavía no las tienen."""
    st = {"ok": 0, "sin_datos": 0, "error": 0}
    qs = partidos_sin_estadisticas()
    for partido in qs[:limite] if limite else qs:
        try:
            st["ok" if guardar_estadisticas(partido) else "sin_datos"] += 1
        except requests.RequestException as exc:
            logger.warning("ESPN summary %s: %s", partido.pk, exc)
            st["error"] += 1
    return st
