"""
Pronóstico "para humanos" de cada partido: lo más probable en resultado,
doble oportunidad y goles, más la simulación Monte Carlo. Lo usan la API
(/api/pronosticos/), el registro histórico de aciertos (PronosticoRegistrado)
y las notificaciones automáticas (trading_engine/notificaciones.py).
"""

from __future__ import annotations

from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from db_models.models import Partido, PronosticoRegistrado
from ml_models.predictor import MatchPredictor, probabilidades_1x2_por_poisson, simular_partido

VENTANA_DIAS = 21
# Backtest walk-forward 2022-26 (n=1148): cuando el modelo (sin mercado) da
# empate >= 27%, el empate ocurrió 33.3% de las veces (n=96) vs 23.2% general.
# El empate casi nunca es el más probable de los tres, pero esto sí es señal.
UMBRAL_PARTIDO_PAREJO = 0.27
SELECCIONES = ("LOCAL", "EMPATE", "VISITANTE")
COMPETICION_POR_LIGA = {"Primera División": "Liga de Primera"}


def nombre_competicion(partido: Partido) -> str:
    return COMPETICION_POR_LIGA.get(partido.liga, partido.liga or "Liga de Primera")


def etiqueta_fecha(partido: Partido) -> str:
    """'Fecha 29' en la liga (por partidos ya disputados de cada equipo); la ronda en copas."""
    ronda = partido.metricas_avanzadas.get("ronda")
    if ronda:
        return ronda
    if partido.liga and partido.liga != "Primera División":
        return partido.liga
    previos = []
    for equipo_id in (partido.equipo_local_id, partido.equipo_visitante_id):
        previos.append(
            Partido.objects.filter(
                Q(equipo_local_id=equipo_id) | Q(equipo_visitante_id=equipo_id),
                liga=partido.liga,
                temporada=partido.temporada,
                fecha_hora__lt=partido.fecha_hora,
            )
            .exclude(estado=Partido.Estado.CANCELADO)
            .count()
        )
    return f"Fecha {max(previos) + 1}"


def _probabilidades(predictor: MatchPredictor, partido: Partido, xg: tuple[float, float], rho: float):
    """
    1X2 del modelo SIN curva de calibración, mezclado con el mercado si hay
    cuotas (peso del modelo: MatchPredictor.PESO_MODELO_VS_MERCADO). Medido walk-forward (dic-2026, liga 2025-26, n=464): la curva
    1X2 empeoraba el log loss (1.0154 -> 1.0306); el Dixon-Coles crudo ya está
    calibrado (favorito 60-80%: predice 64%, ocurre 68%).
    """
    modelo = probabilidades_1x2_por_poisson(xg[0], xg[1], rho)
    mercado = predictor.probabilidades_1x2_mercado(partido)
    if mercado is None:
        return modelo, False
    w = predictor.PESO_MODELO_VS_MERCADO
    return {s: w * modelo[s] + (1 - w) * mercado[s] for s in SELECCIONES}, True


def _prob_over(predictor: MatchPredictor, partido: Partido, xg, rho, calibrar: bool = True) -> float:
    """Modelo (con su curva de goles) mezclado 50/50 con la cuota de más/menos 2.5 si existe."""
    from ml_models.predictor import distribucion_goles_totales, probabilidad_over

    cruda = probabilidad_over(distribucion_goles_totales(xg[0], xg[1], rho), 2.5)
    modelo = predictor._calibrar("OVER_UNDER_2.5", cruda) if calibrar else cruda
    mercado = predictor.probabilidad_over_mercado(partido, 2.5)
    if mercado is None:
        return modelo
    w = predictor.PESO_MODELO_VS_MERCADO_GOLES
    return w * modelo + (1 - w) * mercado


def _cuotas_actuales(partido: Partido) -> dict[tuple[str, str], float]:
    """Última cuota capturada de 1X2 y +-2.5; si no hay, la de cierre de ESPN (partido ya jugado)."""
    from db_models.models import HistorialCuotas

    cuotas = {}
    filas = (
        HistorialCuotas.objects.filter(partido=partido, mercado__in=("1X2", "OVER_UNDER_2.5"))
        .order_by("-capturado_en")
        .values_list("mercado", "seleccion", "cuota_back")
    )
    for mercado, seleccion, cuota in filas:
        cuotas.setdefault((mercado, seleccion), float(cuota))
    cierre = partido.metricas_avanzadas.get("cuotas_cierre") or {}
    for mercado, clave in (("1X2", "1X2"), ("OVER_UNDER_2.5", "OU25")):
        for seleccion, cuota in (cierre.get(clave) or {}).items():
            cuotas.setdefault((mercado, seleccion), float(cuota))
    return cuotas


def evaluar_valor(partido: Partido, p1x2: dict[str, float], p_over: float) -> dict:
    """
    ¿Alguna selección tiene valor con la probabilidad PUBLICADA (modelo +
    mercado) y la cuota actual? Mismas reglas que el scanner (EV >= mínimo,
    Kelly > 0, probabilidad >= PROBABILIDAD_MINIMA_SELECCION). Que lo más
    probable no tenga valor es lo normal: la tarjeta lo dice para que el
    pronóstico no se lea como recomendación de apuesta.
    """
    from django.conf import settings

    from trading_engine.risk_manager import evaluar_apuesta

    cuotas = _cuotas_actuales(partido)
    probs = {("1X2", s): p for s, p in p1x2.items()}
    probs[("OVER_UNDER_2.5", "OVER")] = p_over
    probs[("OVER_UNDER_2.5", "UNDER")] = 1 - p_over
    candidatas = []
    for clave, p in probs.items():
        cuota = cuotas.get(clave)
        if not cuota or cuota <= 1:
            continue
        ev = p * cuota - 1
        ev_ok = p >= settings.PROBABILIDAD_MINIMA_SELECCION and evaluar_apuesta(
            probabilidad_modelo=p, cuota_decimal=cuota, bankroll=1000
        ).es_apuesta_de_valor
        candidatas.append({"mercado": clave[0], "seleccion": clave[1], "probabilidad": round(p, 4),
                           "cuota": cuota, "ev": round(ev, 4), "valor": bool(ev_ok)})
    if not candidatas:
        return {"con_cuotas": False, "hay_valor": False, "mejor": None}
    mejor = max(candidatas, key=lambda c: (c["valor"], c["ev"]))
    return {"con_cuotas": True, "hay_valor": mejor["valor"], "mejor": mejor}


def calcular_pronostico(
    partido: Partido,
    predictor: MatchPredictor,
    xg=None,
    rho=None,
    con_simulacion: bool = True,
    calibrar: bool = True,
    con_valor: bool | None = None,
) -> dict | None:
    """
    None si no hay goles esperados (equipo sin historial suficiente).
    `calibrar=False` para pronósticos reconstruidos: la curva se armó con
    partidos que incluyen a los que se están reconstruyendo (leakage).
    """
    if xg is None:
        xg = predictor.predecir_goles(partido)
    if xg is None:
        return None
    if rho is None:
        rho = partido.metricas_avanzadas.get("dc_rho", 0.0)

    p1x2, usa_mercado = _probabilidades(predictor, partido, xg, rho)
    empate_modelo = probabilidades_1x2_por_poisson(xg[0], xg[1], rho)["EMPATE"]
    dobles = {
        "1X": p1x2["LOCAL"] + p1x2["EMPATE"],
        "X2": p1x2["EMPATE"] + p1x2["VISITANTE"],
        "12": p1x2["LOCAL"] + p1x2["VISITANTE"],
    }
    ganador = max(p1x2, key=p1x2.get)
    # Doble oportunidad que cubre al favorito ("gana o empata"), no "12".
    doble = {"LOCAL": "1X", "VISITANTE": "X2"}.get(ganador) or max(("1X", "X2"), key=dobles.get)
    p_over = _prob_over(predictor, partido, xg, rho, calibrar)

    resultado = {
        "competicion": nombre_competicion(partido),
        "etiqueta_fecha": etiqueta_fecha(partido),
        "xg_local": round(xg[0], 2),
        "xg_visitante": round(xg[1], 2),
        "probabilidades": {k: round(v, 4) for k, v in p1x2.items()},
        "fuente": "modelo+mercado" if usa_mercado else "modelo",
        "partido_parejo": empate_modelo >= UMBRAL_PARTIDO_PAREJO,
        "pronostico": {"mercado": "1X2", "seleccion": ganador, "probabilidad": round(p1x2[ganador], 4)},
        "doble_oportunidad": {"mercado": "DOBLE_OPORTUNIDAD", "seleccion": doble, "probabilidad": round(dobles[doble], 4)},
        "goles": {
            "mercado": "OVER_UNDER_2.5",
            "seleccion": "OVER" if p_over >= 0.5 else "UNDER",
            "probabilidad": round(max(p_over, 1 - p_over), 4),
        },
    }
    if con_simulacion:
        resultado["simulacion"] = simular_partido(xg[0], xg[1], rho=rho, semilla=partido.id)
    # Por defecto solo en la vista (con simulación): el registro y la reconstrucción no lo usan.
    if con_simulacion if con_valor is None else con_valor:
        resultado["valor"] = evaluar_valor(partido, p1x2, p_over)
    return resultado


def proximos_partidos(dias: int = VENTANA_DIAS):
    ahora = timezone.now()
    return (
        Partido.objects.filter(
            estado=Partido.Estado.PROGRAMADO, fecha_hora__gte=ahora, fecha_hora__lte=ahora + timedelta(days=dias)
        )
        .select_related("equipo_local", "equipo_visitante")
        .order_by("fecha_hora")
    )


# ------------------------------------------------------------- registro histórico
def _guardar(partido: Partido, pron: dict, reconstruido: bool) -> PronosticoRegistrado:
    p = pron["probabilidades"]
    obj, _ = PronosticoRegistrado.objects.update_or_create(
        partido=partido,
        defaults={
            "competicion": pron["competicion"],
            "etiqueta_fecha": pron["etiqueta_fecha"],
            "prob_local": p["LOCAL"],
            "prob_empate": p["EMPATE"],
            "prob_visitante": p["VISITANTE"],
            "pick_1x2": pron["pronostico"]["seleccion"],
            "pick_seguro": pron["doble_oportunidad"]["seleccion"],
            "prob_seguro": pron["doble_oportunidad"]["probabilidad"],
            "pick_goles": pron["goles"]["seleccion"],
            "prob_goles": pron["goles"]["probabilidad"],
            "fuente": pron["fuente"],
            "reconstruido": reconstruido,
        },
    )
    return obj


def registrar_proximos() -> int:
    """Actualiza la foto de cada partido que todavía no empieza (se congela al empezar)."""
    predictor = MatchPredictor()
    n = 0
    for partido in proximos_partidos():
        pron = calcular_pronostico(partido, predictor, con_simulacion=False)
        if pron:
            _guardar(partido, pron, reconstruido=False)
            n += 1
    return n


def _resultado(partido: Partido) -> str | None:
    gl, gv = partido.resultado.get("local"), partido.resultado.get("visitante")
    if gl is None or gv is None:
        return None
    return "LOCAL" if gl > gv else "VISITANTE" if gv > gl else "EMPATE"


def evaluar_registrados() -> int:
    """Marca acierto/fallo en los pronósticos cuyos partidos ya terminaron."""
    n = 0
    pendientes = PronosticoRegistrado.objects.filter(
        acierto_1x2__isnull=True, partido__estado=Partido.Estado.FINALIZADO
    ).select_related("partido")
    for reg in pendientes:
        real = _resultado(reg.partido)
        if real is None:
            continue
        total = reg.partido.resultado["local"] + reg.partido.resultado["visitante"]
        cubre = {"1X": ("LOCAL", "EMPATE"), "X2": ("EMPATE", "VISITANTE"), "12": ("LOCAL", "VISITANTE")}
        reg.acierto_1x2 = reg.pick_1x2 == real
        reg.acierto_seguro = real in cubre.get(reg.pick_seguro, ())
        reg.acierto_goles = (total > 2.5) == (reg.pick_goles == "OVER") if reg.pick_goles else None
        reg.save(update_fields=["acierto_1x2", "acierto_seguro", "acierto_goles", "actualizado_en"])
        n += 1
    return n


def reconstruir_temporada(temporada: str) -> int:
    """
    Pronósticos de partidos YA jugados, calculados con el modelo ajustado solo
    con partidos anteriores a cada uno (hasta_fecha) -- sin datos del futuro.
    Quedan marcados reconstruido=True. No pisa fotos reales tomadas en vivo.
    """
    from ml_models.pipelines.team_ratings import LIGA_MODELO, historial_precargado, proyectar_xg, rho_dixon_coles

    predictor = MatchPredictor()
    n = 0
    partidos = (
        Partido.objects.filter(estado=Partido.Estado.FINALIZADO, temporada=temporada)
        .exclude(pronostico_registrado__reconstruido=False)
        .select_related("equipo_local", "equipo_visitante")
        .order_by("fecha_hora")
    )
    with historial_precargado():
        for partido in partidos:
            xg = proyectar_xg(partido.equipo_local_id, partido.equipo_visitante_id, LIGA_MODELO, hasta_fecha=partido.fecha_hora)
            if xg is None:
                continue
            rho = rho_dixon_coles(LIGA_MODELO, hasta_fecha=partido.fecha_hora)
            pron = calcular_pronostico(partido, predictor, xg=xg, rho=rho, con_simulacion=False, calibrar=False)
            if pron:
                _guardar(partido, pron, reconstruido=True)
                PronosticoRegistrado.objects.filter(partido=partido).update(
                    acierto_1x2=None, acierto_seguro=None, acierto_goles=None
                )
                n += 1
    evaluar_registrados()
    return n


def historial_por_fecha(limite: int = 8) -> list[dict]:
    """Aciertos agrupados por fecha/ronda, de la más reciente a la más antigua."""
    regs = (
        PronosticoRegistrado.objects.filter(acierto_1x2__isnull=False)
        .select_related("partido", "partido__equipo_local", "partido__equipo_visitante")
        .order_by("-partido__fecha_hora")
    )
    grupos: dict[tuple, dict] = {}
    for r in regs:
        clave = (r.competicion, r.etiqueta_fecha, r.partido.temporada)
        g = grupos.setdefault(
            clave,
            {
                "competicion": r.competicion,
                "etiqueta_fecha": r.etiqueta_fecha,
                "temporada": r.partido.temporada,
                "ultima_fecha": r.partido.fecha_hora,
                "partidos": 0,
                "aciertos_1x2": 0,
                "aciertos_seguro": 0,
                "aciertos_goles": 0,
                "reconstruido": False,
                "detalle": [],
            },
        )
        g["partidos"] += 1
        g["aciertos_1x2"] += int(bool(r.acierto_1x2))
        g["aciertos_seguro"] += int(bool(r.acierto_seguro))
        g["aciertos_goles"] += int(bool(r.acierto_goles))
        # "Reconstruida" solo si TODOS sus pronósticos lo son (uno recuperado no tiñe la fecha).
        g["_n_rec"] = g.get("_n_rec", 0) + int(r.reconstruido)
        g["reconstruido"] = g["_n_rec"] == g["partidos"]
        g["detalle"].append(
            {
                "local": r.partido.equipo_local.nombre,
                "visitante": r.partido.equipo_visitante.nombre,
                "marcador": f'{r.partido.resultado.get("local")}-{r.partido.resultado.get("visitante")}',
                "pick_1x2": r.pick_1x2,
                "pick_seguro": r.pick_seguro,
                "acierto_1x2": r.acierto_1x2,
                "acierto_seguro": r.acierto_seguro,
            }
        )
        if len(grupos) > limite:
            grupos.pop(clave)
            break
    for g in grupos.values():
        g.pop("_n_rec", None)
    return list(grupos.values())


COMPETICION_PRINCIPAL = "Liga de Primera"


def _metricas(regs: list[PronosticoRegistrado]) -> dict:
    """
    Acierto del modelo y, al lado, el de la regla trivial equivalente: sin el
    baseline el número no significa nada (en esta liga "siempre local o
    empate" ya acierta ~68%, ver GUIA_ARREGLOS_VALUEBET.md arreglo 3).
    """
    n = len(regs)
    if not n:
        return {"partidos": 0}
    goles = [(r.partido.resultado["local"], r.partido.resultado["visitante"]) for r in regs]
    # El accuracy 1X2 global esconde que el modelo casi nunca elige "empate":
    # se desglosa por resultado real (aciertos / partidos que terminaron así).
    por_resultado = {s: {"n": 0, "aciertos": 0, "elegido": 0} for s in SELECCIONES}
    for r, (gl, gv) in zip(regs, goles):
        real = "LOCAL" if gl > gv else "VISITANTE" if gv > gl else "EMPATE"
        por_resultado[real]["n"] += 1
        por_resultado[real]["aciertos"] += int(r.pick_1x2 == real)
        if r.pick_1x2 in por_resultado:
            por_resultado[r.pick_1x2]["elegido"] += 1
    return {
        "por_resultado": por_resultado,
        "partidos": n,
        "en_vivo": sum(not r.reconstruido for r in regs),
        "acierto_1x2": sum(bool(r.acierto_1x2) for r in regs) / n,
        "acierto_seguro": sum(bool(r.acierto_seguro) for r in regs) / n,
        "acierto_goles": sum(bool(r.acierto_goles) for r in regs) / n,
        "baseline": {
            "acierto_1x2": sum(gl > gv for gl, gv in goles) / n,  # siempre local
            "acierto_seguro": sum(gl >= gv for gl, gv in goles) / n,  # siempre local o empate
            "acierto_goles": sum(gl + gv > 2.5 for gl, gv in goles) / n,  # siempre más de 2.5
        },
    }


def resumen_temporada(temporada: str) -> dict:
    """
    Métricas de la LIGA (los ratings se ajustan con partidos de liga y los
    baselines son de liga; mezclar copas no es comparable) en el nivel
    superior, y el desglose por competición en `competiciones`.
    """
    regs = list(
        PronosticoRegistrado.objects.filter(acierto_1x2__isnull=False, partido__temporada=temporada).select_related("partido")
    )
    por_comp: dict[str, list] = {}
    for r in regs:
        if r.partido.resultado.get("local") is None:
            continue
        por_comp.setdefault(r.competicion, []).append(r)
    resumen = {"competicion": COMPETICION_PRINCIPAL, **_metricas(por_comp.get(COMPETICION_PRINCIPAL, []))}
    resumen["competiciones"] = [{"competicion": c, **_metricas(lst)} for c, lst in sorted(por_comp.items())]
    return resumen
