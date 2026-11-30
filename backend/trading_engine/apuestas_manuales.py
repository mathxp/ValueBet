"""
Apuestas que el usuario hizo en su casa de apuestas y registra en la app
(página "Mis apuestas"): simples (Operacion) o combinadas (Combinada con una
AnalisisPartido por pata). Se guardan ACEPTADAS y se resuelven solas con el
resultado real (pipeline horario), o al tiro si el partido ya terminó.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

from db_models.models import AnalisisPartido, Combinada, Operacion, Partido

LINEAS = (1.5, 2.5, 3.5)
SELECCIONES = {
    "1X2": ("LOCAL", "EMPATE", "VISITANTE"),
    "DOBLE_OPORTUNIDAD": ("1X", "X2", "12"),
    **{f"OVER_UNDER_{l}": ("OVER", "UNDER") for l in LINEAS},
}
VENTANA_FUTURO_DIAS = 21
VENTANA_PASADO_DIAS = 3


class ApuestaInvalida(ValueError):
    pass


# ------------------------------------------------------------------- evaluación
def acerto(partido: Partido, mercado: str, seleccion: str) -> bool | None:
    """True/False si el partido terminó; None si aún no."""
    gl, gv = partido.resultado.get("local"), partido.resultado.get("visitante")
    if partido.estado != Partido.Estado.FINALIZADO or gl is None or gv is None:
        return None
    real = "LOCAL" if gl > gv else "VISITANTE" if gv > gl else "EMPATE"
    if mercado == "1X2":
        return seleccion == real
    if mercado == "DOBLE_OPORTUNIDAD":
        return real in {"1X": ("LOCAL", "EMPATE"), "X2": ("EMPATE", "VISITANTE"), "12": ("LOCAL", "VISITANTE")}[seleccion]
    if mercado.startswith("OVER_UNDER_"):
        linea = float(mercado.removeprefix("OVER_UNDER_"))
        return (gl + gv > linea) == (seleccion == "OVER")
    return None


# ------------------------------------------------------------------- probabilidades
def _probabilidades(partido: Partido, predictor) -> dict[str, dict[str, float]] | None:
    from ml_models.pipelines.team_ratings import LIGA_MODELO, proyectar_xg, rho_dixon_coles
    from ml_models.predictor import distribucion_goles_totales, probabilidad_over
    from ml_models.pronosticos import _probabilidades as p1x2_modelo_mercado

    xg = None
    m = partido.metricas_avanzadas
    if m.get("xg_local") and m.get("xg_visitante"):
        xg, rho = (m["xg_local"], m["xg_visitante"]), m.get("dc_rho", 0.0)
    else:
        xg = proyectar_xg(partido.equipo_local_id, partido.equipo_visitante_id, LIGA_MODELO, hasta_fecha=partido.fecha_hora)
        rho = rho_dixon_coles(LIGA_MODELO, hasta_fecha=partido.fecha_hora)
    if xg is None:
        return None
    p, _ = p1x2_modelo_mercado(predictor, partido, xg, rho)
    salida = {
        "1X2": dict(p),
        "DOBLE_OPORTUNIDAD": {
            "1X": p["LOCAL"] + p["EMPATE"],
            "X2": p["EMPATE"] + p["VISITANTE"],
            "12": p["LOCAL"] + p["VISITANTE"],
        },
    }
    dist = distribucion_goles_totales(xg[0], xg[1], rho)
    for linea in LINEAS:
        over = predictor._calibrar(f"OVER_UNDER_{linea}", probabilidad_over(dist, linea))
        salida[f"OVER_UNDER_{linea}"] = {"OVER": over, "UNDER": 1 - over}
    return {k: {s: round(v, 4) for s, v in d.items()} for k, d in salida.items()}


def opciones() -> list[dict]:
    """Partidos que se pueden registrar (próximos + recién jugados) con la probabilidad por selección."""
    from api.views import PartidoSerializer
    from ml_models.predictor import MatchPredictor
    from ml_models.pronosticos import etiqueta_fecha, nombre_competicion

    ahora = timezone.now()
    partidos = (
        Partido.objects.filter(
            fecha_hora__gte=ahora - timedelta(days=VENTANA_PASADO_DIAS),
            fecha_hora__lte=ahora + timedelta(days=VENTANA_FUTURO_DIAS),
        )
        .exclude(estado__in=[Partido.Estado.CANCELADO, Partido.Estado.POSPUESTO])
        .select_related("equipo_local", "equipo_visitante")
        .order_by("fecha_hora")
    )
    predictor = MatchPredictor()
    salida = []
    for partido in partidos:
        probs = _probabilidades(partido, predictor)
        if probs is None:
            continue
        salida.append(
            {
                "partido": PartidoSerializer(partido).data,
                "competicion": nombre_competicion(partido),
                "etiqueta_fecha": etiqueta_fecha(partido),
                "probabilidades": probs,
            }
        )
    return salida


# ------------------------------------------------------------------- registro
def _decimal(valor, campo: str) -> Decimal:
    try:
        d = Decimal(str(valor).replace(",", "."))
    except (InvalidOperation, TypeError):
        raise ApuestaInvalida(f"{campo} no es un número válido.") from None
    if d <= 0:
        raise ApuestaInvalida(f"{campo} debe ser mayor que 0.")
    return d


@transaction.atomic
def registrar(datos: dict) -> dict:
    """
    datos = {
      "patas": [{"partido_id": 1, "mercado": "1X2", "seleccion": "LOCAL", "cuota": "1.80"?}, ...],
      "cuota_total": "4.13"?,   # obligatoria si alguna pata no trae cuota
      "stake": "300",
    }
    1 pata -> Operacion; 2+ -> Combinada. Queda ACEPTADA y se resuelve si ya hay resultado.
    """
    from ml_models.predictor import MatchPredictor

    patas = datos.get("patas") or []
    if not patas:
        raise ApuestaInvalida("Agrega al menos un partido.")
    ids = [p.get("partido_id") for p in patas]
    if len(set(ids)) != len(ids):
        raise ApuestaInvalida("No se puede repetir el mismo partido en una combinada.")
    stake = _decimal(datos.get("stake"), "El monto")

    predictor = MatchPredictor()
    filas = []
    for p in patas:
        mercado, seleccion = p.get("mercado"), p.get("seleccion")
        if seleccion not in SELECCIONES.get(mercado, ()):
            raise ApuestaInvalida(f"Selección no válida: {mercado} / {seleccion}.")
        try:
            partido = Partido.objects.get(pk=p.get("partido_id"))
        except Partido.DoesNotExist:
            raise ApuestaInvalida("Partido no encontrado.") from None
        probs = _probabilidades(partido, predictor)
        prob = probs[mercado][seleccion] if probs else None
        cuota = _decimal(p["cuota"], "La cuota") if p.get("cuota") not in (None, "") else None
        filas.append((partido, mercado, seleccion, prob, cuota, probs))

    if len(filas) == 1:
        partido, mercado, seleccion, prob, cuota, _ = filas[0]
        cuota = cuota or (_decimal(datos.get("cuota_total"), "La cuota") if datos.get("cuota_total") else None)
        if cuota is None:
            raise ApuestaInvalida("Falta la cuota.")
        op = Operacion.objects.create(
            partido=partido,
            mercado=mercado,
            seleccion=seleccion,
            probabilidad_modelo=prob or 0.0,
            cuota_apostada=cuota,
            valor_esperado=(prob or 0.0) * float(cuota) - 1,
            kelly_fraccion_usada=0.0,
            stake=stake,
            estado=Operacion.Estado.ACEPTADA,
            metadata={"manual": True},
        )
        resolver_operaciones_aceptadas(Operacion.objects.filter(pk=op.pk))
        op.refresh_from_db()
        return {"tipo": "simple", "id": op.id, "estado": op.estado, "pnl": op.pnl}

    if datos.get("cuota_total"):
        cuota_total = _decimal(datos["cuota_total"], "La cuota total")
    elif all(f[4] for f in filas):
        cuota_total = Decimal("1")
        for f in filas:
            cuota_total *= f[4]
    else:
        raise ApuestaInvalida("Indica la cuota de cada pata o la cuota total de la combinada.")

    analisis = []
    prob_total = 1.0
    for partido, mercado, seleccion, prob, cuota, probs in filas:
        p1x2 = (probs or {}).get("1X2", {})
        analisis.append(
            AnalisisPartido.objects.create(
                partido=partido,
                mercado=mercado,
                seleccion_evaluada=seleccion,
                probabilidad_seleccion=prob,
                probabilidad_local=p1x2.get("LOCAL"),
                probabilidad_empate=p1x2.get("EMPATE"),
                probabilidad_visitante=p1x2.get("VISITANTE"),
                cuota_mercado=cuota,
                recomendacion=AnalisisPartido.Recomendacion.NO_BET,
                motivo_no_bet="Pata de combinada registrada manualmente por el usuario",
                modelo_utilizado="manual",
            )
        )
        prob_total *= prob or 0.0
    comb = Combinada.objects.create(
        cuota_combinada=cuota_total.quantize(Decimal("0.001")),
        probabilidad_combinada=prob_total,
        valor_esperado=prob_total * float(cuota_total) - 1,
        kelly_fraccion_usada=0.0,
        stake=stake,
        estado=Combinada.Estado.ACEPTADA,
    )
    comb.patas.set(analisis)
    from trading_engine.combinador import resolver_combinadas_aceptadas

    resolver_combinadas_aceptadas()
    comb.refresh_from_db()
    return {"tipo": "combinada", "id": comb.id, "estado": comb.estado, "pnl": comb.pnl}


# ------------------------------------------------------------------- resolución
def resolver_operaciones_aceptadas(qs=None) -> int:
    """Marca GANADA/PERDIDA las apuestas simples aceptadas cuyo partido ya terminó."""
    if qs is None:
        qs = Operacion.objects.filter(estado=Operacion.Estado.ACEPTADA)
    n = 0
    for op in qs.filter(estado=Operacion.Estado.ACEPTADA).select_related(
        "partido__equipo_local", "partido__equipo_visitante"
    ):
        resultado = acerto(op.partido, op.mercado, op.seleccion)
        if resultado is None:
            continue
        op.marcar_ganada() if resultado else op.marcar_perdida()
        n += 1
        try:
            from db_models.models import Notificacion
            from trading_engine.notificaciones import notificar

            p = op.partido
            notificar(
                f"op:{op.pk}:{op.estado}",
                Notificacion.Tipo.VALUE_BET,
                f"{'✅ Apuesta ganada' if resultado else '❌ Apuesta perdida'}: "
                f"{p.equipo_local.nombre} {p.resultado.get('local')}-{p.resultado.get('visitante')} {p.equipo_visitante.nombre}",
                f"{'Ganancia' if resultado else 'Pérdida'}: ${abs(op.pnl):,.0f}".replace(",", "."),
                "/apuestas",
            )
        except Exception:  # noqa: BLE001
            pass
    return n
