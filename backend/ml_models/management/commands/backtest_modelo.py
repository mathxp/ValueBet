"""
Backtesting con datos históricos, evitando data leakage: para cada partido
finalizado, calcula el rating de ataque/defensa y la proyección de xG
usando SOLO los partidos que ya habían terminado ANTES de esa fecha (ver
`hasta_fecha` en team_ratings.py) -- nunca información del futuro respecto
al partido que se está evaluando.

Compara el modelo de Poisson contra un baseline simple y honesto: el prior
neutro (45% local / 27% empate / 28% visitante) que describe prompt.md
sección 3.4 -- el que este mismo proyecto usaba antes de tener historial
real y decidió dejar de usar. No se inventa un baseline más sofisticado
porque no hace falta: si el modelo de Poisson no le gana ni a esto, no
vale la pena seguir.

El ROI de las value bets se simula con la cuota de CIERRE real de cada
partido (ESPN, mediana entre casas: metricas_avanzadas["cuotas_cierre"],
ver manage.py backfill_estadisticas_espn --cuotas), con las mismas reglas
que el scanner y stake fijo. Se guarda en ResultadoBacktest("1X2").detalle.
"""

from decimal import Decimal

from django.conf import settings
from django.core.management.base import BaseCommand

from data_ingestion.tasks import LINEAS_OVER_UNDER_VALIDAS
from db_models.models import CalibracionMercado, Partido, ResultadoBacktest
from ml_models.pipelines.calibracion import calcular_reporte, construir_curva_calibracion
from ml_models.predictor import distribucion_goles_totales, probabilidad_over, probabilidades_1x2_por_poisson
from ml_models.pipelines.team_ratings import COPAS, LIGA_MODELO, historial_precargado, proyectar_xg, rho_dixon_coles
from trading_engine.risk_manager import evaluar_apuesta

PRIOR_BASELINE = {"LOCAL": 0.45, "EMPATE": 0.27, "VISITANTE": 0.28}
LINEAS_OVER_UNDER_AUDITADAS = ["0.5", "1.5", "2.5", "3.5", "4.5"]
BANKROLL_SIMULADO = Decimal("1000")


CLASES = ("LOCAL", "EMPATE", "VISITANTE")
CORTES_EMPATE = (0.0, 0.20, 0.24, 0.27, 1.01)


def _detalle_1x2(confusion: dict, pares_empate: list[tuple[float, int]]) -> dict:
    """
    Desglose del accuracy 1X2. El favorito del modelo casi nunca es el empate
    (rara vez es el máximo de los tres) aunque su probabilidad esté bien
    calibrada: el número global esconde eso.
    """
    total = sum(sum(f.values()) for f in confusion.values()) or 1
    buckets = []
    for lo, hi in zip(CORTES_EMPATE, CORTES_EMPATE[1:]):
        en = [(p, y) for p, y in pares_empate if lo <= p < hi]
        if len(en) >= 10:
            buckets.append(
                {
                    "rango": f"{lo * 100:.0f}-{min(hi, 1) * 100:.0f}%",
                    "n": len(en),
                    "predicho": round(sum(p for p, _ in en) / len(en), 4),
                    "real": round(sum(y for _, y in en) / len(en), 4),
                }
            )
    return {
        "confusion": confusion,
        "acierto_por_resultado": {
            r: (confusion[r][r] / sum(confusion[r].values())) if sum(confusion[r].values()) else 0.0 for r in CLASES
        },
        "predicho": {p: sum(confusion[r][p] for r in CLASES) / total for p in CLASES},
        "real": {r: sum(confusion[r].values()) / total for r in CLASES},
        "empate_buckets": buckets,
    }


def _resultado_1x2(goles_local: int, goles_visita: int) -> str:
    if goles_local > goles_visita:
        return "LOCAL"
    if goles_local == goles_visita:
        return "EMPATE"
    return "VISITANTE"


class Command(BaseCommand):
    help = "Backtesting histórico del modelo de Poisson (accuracy, Brier, log loss, ROI simulado), sin data leakage."

    def add_arguments(self, parser):
        parser.add_argument(
            "--guardar-calibracion",
            action="store_true",
            help=(
                "Además de imprimir el reporte, guarda la curva de calibración medida en "
                "CalibracionMercado para las líneas de Over/Under vigentes (ver "
                "LINEAS_OVER_UNDER_VALIDAS) -- ml_models.predictor la usa desde ese momento para "
                "corregir la probabilidad cruda antes de calcular edge/EV."
            ),
        )

    def handle(self, *args, **options):
        with historial_precargado():
            self._handle(*args, **options)

    def _handle(self, *args, **options):
        partidos = list(
            Partido.objects.filter(estado=Partido.Estado.FINALIZADO)
            .exclude(liga__in=COPAS)
            .exclude(resultado={})
            .select_related("equipo_local", "equipo_visitante")
            .order_by("fecha_hora")
        )

        pares_modelo: list[tuple[float, int]] = []  # decomposición 3-way (prob por clase, ocurrió)
        pares_baseline: list[tuple[float, int]] = []
        pares_favorito_modelo: list[tuple[float, int]] = []
        aciertos_modelo = aciertos_baseline = 0
        confusion = {r: {p: 0 for p in CLASES} for r in CLASES}  # real -> predicho -> n
        pares_empate: list[tuple[float, int]] = []
        pares_over_under: dict[str, list[tuple[float, int]]] = {linea: [] for linea in LINEAS_OVER_UNDER_AUDITADAS}

        evaluados = 0
        sin_historial_suficiente = 0
        roi = {
            m: {"total": {"n": 0, "pnl": 0.0, "aciertos": 0}, "temporadas": {}}
            for m in ("1X2", "OVER_UNDER_2.5", "TOTAL")
        }

        for partido in partidos:
            goles_local = partido.resultado.get("local")
            goles_visita = partido.resultado.get("visitante")
            if goles_local is None or goles_visita is None:
                continue

            proyeccion = proyectar_xg(
                partido.equipo_local_id,
                partido.equipo_visitante_id,
                LIGA_MODELO,
                hasta_fecha=partido.fecha_hora,
            )
            rho = rho_dixon_coles(LIGA_MODELO, hasta_fecha=partido.fecha_hora)
            if proyeccion is None:
                sin_historial_suficiente += 1
                continue

            evaluados += 1
            xg_local, xg_visitante = proyeccion
            probs_modelo = probabilidades_1x2_por_poisson(xg_local, xg_visitante, rho)
            resultado_real = _resultado_1x2(goles_local, goles_visita)

            for clase in ("LOCAL", "EMPATE", "VISITANTE"):
                ocurrio = int(clase == resultado_real)
                pares_modelo.append((probs_modelo[clase], ocurrio))
                pares_baseline.append((PRIOR_BASELINE[clase], ocurrio))

            favorito_modelo = max(probs_modelo, key=probs_modelo.get)
            favorito_baseline = max(PRIOR_BASELINE, key=PRIOR_BASELINE.get)
            aciertos_modelo += int(favorito_modelo == resultado_real)
            aciertos_baseline += int(favorito_baseline == resultado_real)
            pares_favorito_modelo.append((probs_modelo[favorito_modelo], int(favorito_modelo == resultado_real)))
            confusion[resultado_real][favorito_modelo] += 1
            pares_empate.append((probs_modelo["EMPATE"], int(resultado_real == "EMPATE")))

            distribucion = distribucion_goles_totales(xg_local, xg_visitante, rho)
            total_real = goles_local + goles_visita
            for linea in LINEAS_OVER_UNDER_AUDITADAS:
                prob_over_linea = probabilidad_over(distribucion, float(linea))
                ocurrio_over = int(total_real > float(linea))
                pares_over_under[linea].append((prob_over_linea, ocurrio_over))

            # ROI de las value bets con la cuota de CIERRE de ESPN (mediana entre
            # casas, metricas_avanzadas["cuotas_cierre"]): mismas reglas que el
            # scanner (EV 5-35%, Kelly > 0, probabilidad >= PROBABILIDAD_MINIMA_SELECCION),
            # stake fijo de 1 unidad para que el ROI no dependa del tamaño de cada apuesta.
            cierre = partido.metricas_avanzadas.get("cuotas_cierre") or {}
            p_over = probabilidad_over(distribucion, 2.5)
            candidatas = [("1X2", s, probs_modelo[s], (cierre.get("1X2") or {}).get(s), s == resultado_real) for s in CLASES]
            ou = cierre.get("OU25") or {}
            candidatas += [
                ("OVER_UNDER_2.5", "OVER", p_over, ou.get("OVER"), total_real > 2.5),
                ("OVER_UNDER_2.5", "UNDER", 1 - p_over, ou.get("UNDER"), total_real < 2.5),
            ]
            for mercado, _sel, prob, cuota, gano in candidatas:
                if not cuota or prob < settings.PROBABILIDAD_MINIMA_SELECCION:
                    continue
                evaluacion = evaluar_apuesta(probabilidad_modelo=prob, cuota_decimal=float(cuota), bankroll=BANKROLL_SIMULADO)
                if not (evaluacion.es_apuesta_de_valor and evaluacion.stake_sugerido > 0):
                    continue
                resultado = float(cuota) - 1 if gano else -1.0
                for clave in (mercado, "TOTAL"):
                    for grupo in (roi[clave]["total"], roi[clave]["temporadas"].setdefault(partido.temporada, {"n": 0, "pnl": 0.0, "aciertos": 0})):
                        grupo["n"] += 1
                        grupo["pnl"] += resultado
                        grupo["aciertos"] += int(gano)

        self.stdout.write(f"Partidos evaluados: {evaluados} (sin historial suficiente todavía: {sin_historial_suficiente})")

        if evaluados == 0:
            self.stdout.write("No hay partidos evaluables -- no se calcula nada.")
            return

        self.stdout.write("\n=== Accuracy (favorito del modelo, 1X2) ===")
        self.stdout.write(f"  Modelo:   {aciertos_modelo}/{evaluados}  ({aciertos_modelo / evaluados:.1%})")
        self.stdout.write(f"  Baseline: {aciertos_baseline}/{evaluados}  ({aciertos_baseline / evaluados:.1%})  (siempre predice LOCAL, prior 45/27/28)")

        detalle_1x2 = _detalle_1x2(confusion, pares_empate)
        self.stdout.write("\n=== Matriz de confusión 1X2 (real -> predicho) ===")
        for real in CLASES:
            fila = confusion[real]
            self.stdout.write(
                f"  {real:9s} n={sum(fila.values()):<5} predicho L/E/V={fila['LOCAL']}/{fila['EMPATE']}/{fila['VISITANTE']}  "
                f"acierto {detalle_1x2['acierto_por_resultado'][real]:.1%}"
            )
        self.stdout.write(
            "  Predice: " + "  ".join(f"{c} {detalle_1x2['predicho'][c]:.1%}" for c in CLASES)
            + "  |  Ocurre: " + "  ".join(f"{c} {detalle_1x2['real'][c]:.1%}" for c in CLASES)
        )
        self.stdout.write("  Calibración de la probabilidad de EMPATE:")
        for b in detalle_1x2["empate_buckets"]:
            self.stdout.write(f"    {b['rango']:>7}: n={b['n']:<5} predicho={b['predicho']:.1%}  real={b['real']:.1%}")

        self.stdout.write("\n=== Brier score / Log loss (3-way, 1X2) ===")
        reporte_modelo = calcular_reporte("modelo", pares_modelo)
        reporte_baseline = calcular_reporte("baseline", pares_baseline)
        self.stdout.write(f"  Modelo:   brier={reporte_modelo.brier_score}  log_loss={reporte_modelo.log_loss}")
        self.stdout.write(f"  Baseline: brier={reporte_baseline.brier_score}  log_loss={reporte_baseline.log_loss}")

        self.stdout.write("\n=== Calibración del favorito del modelo (1X2) ===")
        reporte_favorito = calcular_reporte("favorito", pares_favorito_modelo)
        if not reporte_favorito.datos_suficientes:
            self.stdout.write(f"  Datos insuficientes: {reporte_favorito.n} casos, mínimo 20.")
        else:
            for bucket in reporte_favorito.buckets:
                if bucket.n == 0:
                    continue
                self.stdout.write(f"    {bucket.rango:>8}: n={bucket.n:<4} predicho={bucket.prob_promedio:.1%}  real={bucket.frecuencia_real:.1%}")

        self.stdout.write("\n=== Over/Under por línea (incluye 4.5 solo para auditar por qué se sacó) ===")
        reportes_over_under = {}
        for linea in LINEAS_OVER_UNDER_AUDITADAS:
            reporte_linea = calcular_reporte(f"OVER_UNDER_{linea}", pares_over_under[linea])
            reportes_over_under[linea] = reporte_linea
            if not reporte_linea.datos_suficientes:
                self.stdout.write(f"  Más de {linea}: datos insuficientes ({reporte_linea.n} casos).")
                continue
            self.stdout.write(f"  Más de {linea}: brier={reporte_linea.brier_score}  log_loss={reporte_linea.log_loss}  n={reporte_linea.n}")
            # Un Brier score bajo en un evento poco frecuente (ej. "más de 4.5
            # goles", raro dado que esta liga promedia ~2.7 goles/partido) no
            # prueba buena calibración por sí solo -- puede ser solo el
            # resultado de acertar casi siempre "no" por la base rate. La
            # tabla de calibración es la que de verdad lo confirma o lo
            # desmiente.
            for bucket in reporte_linea.buckets:
                if bucket.n == 0:
                    continue
                diferencia = abs(bucket.prob_promedio - bucket.frecuencia_real)
                alerta = "  <-- descalibrado" if diferencia > 0.15 else ""
                self.stdout.write(
                    f"      {bucket.rango:>8}: n={bucket.n:<5} predicho={bucket.prob_promedio:.1%}  real={bucket.frecuencia_real:.1%}{alerta}"
                )

        self.stdout.write("\n=== ROI de las value bets con cuota de cierre (stake fijo 1, reglas del scanner) ===")
        for mercado, datos in roi.items():
            t = datos["total"]
            if not t["n"]:
                self.stdout.write(f"  {mercado}: sin apuestas (¿faltan cuotas de cierre? manage.py backfill_estadisticas_espn --cuotas)")
                continue
            por_temporada = "  ".join(
                f"{s}: {v['pnl'] / v['n']:+.1%} (n={v['n']})" for s, v in sorted(datos["temporadas"].items())
            )
            self.stdout.write(
                f"  {mercado:15s} apuestas={t['n']:<4} acierto={t['aciertos'] / t['n']:.1%}  "
                f"ROI={t['pnl'] / t['n']:+.1%} (±{1 / t['n'] ** 0.5:.0%})  |  {por_temporada}"
            )
        detalle_1x2["roi_value_bets"] = {
            m: {
                "total": {**d["total"], "roi": d["total"]["pnl"] / d["total"]["n"] if d["total"]["n"] else None},
                "temporadas": {s: {**v, "roi": v["pnl"] / v["n"]} for s, v in sorted(d["temporadas"].items())},
            }
            for m, d in roi.items()
        }

        if options["guardar_calibracion"]:
            # 1X2 ya no se calibra: la curva empeoraba el modelo medida walk-forward
            # (ver ml_models/predictor.py:predecir_probabilidad_1x2). Se borra la vieja.
            CalibracionMercado.objects.filter(mercado="1X2").delete()
            self._guardar_calibracion(pares_over_under)
            self._guardar_resultado_backtest(
                evaluados, aciertos_modelo, aciertos_baseline,
                reporte_modelo, reporte_baseline, reporte_favorito, reportes_over_under, detalle_1x2,
            )

    def _guardar_calibracion_1x2(self, pares_modelo: list[tuple[float, int]]):
        """
        Guarda la curva de calibración del mercado 1X2 a partir de los pares
        (probabilidad de la clase, ocurrió) de las 3 clases combinadas
        (LOCAL/EMPATE/VISITANTE) -- mismo criterio que _guardar_calibracion
        para Over/Under: sin muestra confiable, se borra la curva vieja en vez
        de dejarla desactualizada.
        """
        self.stdout.write("\n=== Guardando curva de calibración (1X2) ===")
        curva = construir_curva_calibracion(pares_modelo)
        if curva is None:
            borrados, _ = CalibracionMercado.objects.filter(mercado="1X2").delete()
            self.stdout.write(f"  1X2: sin muestra confiable todavía -- {'se borró la curva vieja' if borrados else 'sin curva'}.")
            return

        CalibracionMercado.objects.update_or_create(
            mercado="1X2", defaults={"puntos": curva, "n_total": len(pares_modelo)}
        )
        self.stdout.write(f"  1X2: curva guardada con {len(curva)} puntos (n={len(pares_modelo)}).")

    def _guardar_calibracion(self, pares_over_under: dict[str, list[tuple[float, int]]]):
        """
        Guarda la curva de calibración medida para cada línea de Over/Under
        VIGENTE (nunca para 4.5 -- ya no se recomienda, no tiene sentido
        corregir una probabilidad que no se va a usar). Si la muestra no
        alcanza para armar una curva confiable, borra cualquier curva vieja
        para ese mercado en vez de dejar una desactualizada.
        """
        self.stdout.write("\n=== Guardando curva de calibración (Over/Under) ===")
        for linea in LINEAS_OVER_UNDER_VALIDAS:
            mercado = f"OVER_UNDER_{linea}"
            pares = pares_over_under.get(linea, [])
            curva = construir_curva_calibracion(pares)
            if curva is None:
                borrados, _ = CalibracionMercado.objects.filter(mercado=mercado).delete()
                self.stdout.write(f"  {mercado}: sin muestra confiable todavía -- {'se borró la curva vieja' if borrados else 'sin curva'}.")
                continue

            CalibracionMercado.objects.update_or_create(
                mercado=mercado, defaults={"puntos": curva, "n_total": len(pares)}
            )
            self.stdout.write(f"  {mercado}: curva guardada con {len(curva)} puntos (n={len(pares)}).")

    def _guardar_resultado_backtest(
        self, evaluados, aciertos_modelo, aciertos_baseline,
        reporte_modelo, reporte_baseline, reporte_favorito, reportes_over_under, detalle_1x2=None,
    ):
        """
        Guarda una foto de este backtest en ResultadoBacktest -- lo que hoy
        sólo se imprime por consola, ahora también queda disponible para el
        dashboard (correr el backtest completo tarda ~66s, demasiado para un
        endpoint síncrono). Se guarda para "1X2" y para TODAS las líneas de
        Over/Under auditadas, incluida 4.5 -- aunque 4.5 no se recomienda en
        vivo (ver LINEAS_OVER_UNDER_VALIDAS), su diagnóstico es información
        real que vale la pena mostrar para decidir si en algún momento se
        reincorpora ya con calibración.
        """
        self.stdout.write("\n=== Guardando resultado de backtest (dashboard) ===")

        buckets_favorito = (
            [
                {"rango": b.rango, "n": b.n, "predicho": b.prob_promedio, "real": b.frecuencia_real}
                for b in reporte_favorito.buckets
                if b.n > 0
            ]
            if reporte_favorito.datos_suficientes
            else []
        )
        ResultadoBacktest.objects.update_or_create(
            mercado="1X2",
            defaults={
                "n": evaluados,
                "brier_score": reporte_modelo.brier_score,
                "log_loss": reporte_modelo.log_loss,
                "accuracy": aciertos_modelo / evaluados,
                "brier_score_baseline": reporte_baseline.brier_score,
                "log_loss_baseline": reporte_baseline.log_loss,
                "accuracy_baseline": aciertos_baseline / evaluados,
                "buckets": buckets_favorito,
                "detalle": detalle_1x2 or {},
            },
        )
        self.stdout.write(f"  1X2: guardado (n={evaluados}).")

        for linea, reporte_linea in reportes_over_under.items():
            mercado = f"OVER_UNDER_{linea}"
            if not reporte_linea.datos_suficientes:
                borrados, _ = ResultadoBacktest.objects.filter(mercado=mercado).delete()
                self.stdout.write(f"  {mercado}: datos insuficientes -- {'se borró el resultado viejo' if borrados else 'sin guardar'}.")
                continue

            buckets = [
                {"rango": b.rango, "n": b.n, "predicho": b.prob_promedio, "real": b.frecuencia_real}
                for b in reporte_linea.buckets
                if b.n > 0
            ]
            ResultadoBacktest.objects.update_or_create(
                mercado=mercado,
                defaults={
                    "n": reporte_linea.n,
                    "brier_score": reporte_linea.brier_score,
                    "log_loss": reporte_linea.log_loss,
                    "accuracy": None,
                    "brier_score_baseline": None,
                    "log_loss_baseline": None,
                    "accuracy_baseline": None,
                    "buckets": buckets,
                },
            )
            self.stdout.write(f"  {mercado}: guardado (n={reporte_linea.n}).")
