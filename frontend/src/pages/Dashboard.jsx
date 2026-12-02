import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";

import Card from "../components/Card";
import EnVivo from "../components/EnVivo";
import { AccionesCombinada } from "../components/CombinadasList";
import { AccionesOperacion } from "../components/OperationsTable";
import PartidoCell from "../components/PartidoCell";
import PnlLineChart from "../components/PnlLineChart";
import StatusBadge from "../components/StatusBadge";
import TeamCrest from "../components/TeamCrest";
import { aceptarOperacion, getApuestasValor, getBacktest, getCombinadas, getHistorialPronosticos, getOperaciones, getPronosticos, getResumenOperaciones } from "../services/api";
import { etiquetaPronostico, formatCurrency, formatOdds, formatPercent, formatSeleccion } from "../utils/format";
import "./Dashboard.css";

const ICONO_RACHA = { WON: "G", LOST: "P", VOID: "A" };

function Resumen({ resumen, pendientes }) {
  const pnl = Number(resumen?.pnl_total ?? 0);
  const marca = resumen?.marca ?? { ganadas: 0, perdidas: 0, anuladas: 0 };
  return (
    <section className={`dash-hero ${pnl >= 0 ? "dash-hero--positivo" : "dash-hero--negativo"}`}>
      <div className="dash-hero__principal">
        <span className="dash-hero__label">Ganancia total</span>
        <span className="dash-hero__valor">{formatCurrency(pnl)}</span>
        {resumen?.roi != null && (
          <span className="dash-hero__roi">
            {resumen.roi >= 0 ? "▲" : "▼"} {formatPercent(resumen.roi)} de retorno sobre {formatCurrency(resumen.apostado)} apostados
          </span>
        )}
      </div>

      <div className="dash-hero__stats">
        <div>
          <span className="dash-hero__stat">{resumen?.win_rate != null ? formatPercent(resumen.win_rate) : "–"}</span>
          <span className="dash-hero__stat-label">aciertos</span>
        </div>
        <div>
          <span className="dash-hero__stat">
            {marca.ganadas}-{marca.perdidas}
            {marca.anuladas ? `-${marca.anuladas}` : ""}
          </span>
          <span className="dash-hero__stat-label" title="Ganadas - Perdidas - Anuladas">
            marca G-P{marca.anuladas ? "-A" : ""}
          </span>
        </div>
        <div>
          <span className="dash-hero__stat">{pendientes}</span>
          <span className="dash-hero__stat-label">por resolver</span>
        </div>
      </div>

      {resumen?.racha?.length > 0 && (
        <div className="dash-hero__racha" aria-label="Últimos resultados">
          <span className="dash-hero__stat-label">Últimas {resumen.racha.length}</span>
          <div className="dash-racha">
            {resumen.racha.map((estado, i) => (
              <span key={i} className={`dash-racha__punto dash-racha__punto--${estado}`} title={estado}>
                {ICONO_RACHA[estado] ?? "·"}
              </span>
            ))}
          </div>
        </div>
      )}
    </section>
  );
}

function MejoresDeLaFecha({ pronosticos }) {
  const top = [...pronosticos]
    .sort((a, b) => b.doble_oportunidad.probabilidad - a.doble_oportunidad.probabilidad)
    .slice(0, 3);
  if (!top.length) return null;
  return (
    <Card title="Lo mejor de la próxima fecha" action={<Link className="dash-link" to="/">Ver todo →</Link>}>
      <ul className="dash-top">
        {top.map((x, i) => (
          <li key={x.partido.id} className="dash-top__item">
            <span className="dash-top__rank">{i + 1}</span>
            <div className="dash-top__escudos">
              <TeamCrest equipo={x.partido.equipo_local} className="dash-top__escudo" />
              <TeamCrest equipo={x.partido.equipo_visitante} className="dash-top__escudo" />
            </div>
            <div className="dash-top__texto">
              <strong>{etiquetaPronostico(x.doble_oportunidad, x.partido)}</strong>
              <span>
                {x.partido.equipo_local.nombre} vs {x.partido.equipo_visitante.nombre}
              </span>
            </div>
            <span className="dash-top__prob">{formatPercent(x.doble_oportunidad.probabilidad)}</span>
          </li>
        ))}
      </ul>
    </Card>
  );
}

function Confiabilidad({ backtest, temporada }) {
  const m = backtest?.mercados?.find((x) => x.mercado === "1X2");
  if (!m) return null;
  return (
    <Card title="¿Qué tan confiable es el modelo?">
      <p className="dash-conf__intro">
        Probado contra <strong>{m.n.toLocaleString("es-CL")}</strong> partidos reales de la liga, prediciendo cada uno
        solo con lo que se sabía antes de jugarse.
      </p>
      <div className="dash-conf__kpis">
        <div>
          <span className="dash-conf__kpi">{formatPercent(m.accuracy)}</span>
          <span className="dash-conf__kpi-label">acierta el resultado</span>
        </div>
        <div>
          <span className="dash-conf__kpi dash-conf__kpi--muted">{formatPercent(m.accuracy_baseline)}</span>
          <span className="dash-conf__kpi-label">si apostaras siempre al local</span>
        </div>
      </div>
      {m.detalle?.acierto_por_resultado && (
        <div className="dash-conf__temporada">
          <span>Ese acierto, según cómo terminó el partido</span>
          ganó el local <strong>{formatPercent(m.detalle.acierto_por_resultado.LOCAL)}</strong> · ganó la visita{" "}
          <strong>{formatPercent(m.detalle.acierto_por_resultado.VISITANTE)}</strong> · empate{" "}
          <strong>{formatPercent(m.detalle.acierto_por_resultado.EMPATE)}</strong>
          {m.detalle.empate_buckets?.length > 0 && (
            <>
              . El empate casi nunca es el más probable de los tres, pero su probabilidad está bien estimada: dice{" "}
              {m.detalle.empate_buckets.map((b) => `${formatPercent(b.predicho)} → pasa ${formatPercent(b.real)}`).join(" · ")}
            </>
          )}
        </div>
      )}
      {temporada?.partidos > 0 && (
        <div className="dash-conf__temporada">
          <span>Liga {temporada.anio} · {temporada.partidos} partidos</span>
          <strong>{formatPercent(temporada.acierto_1x2)}</strong> en el resultado (siempre local:{" "}
          {formatPercent(temporada.baseline?.acierto_1x2)}) · <strong>{formatPercent(temporada.acierto_goles)}</strong>{" "}
          en goles (siempre más de 2.5: {formatPercent(temporada.baseline?.acierto_goles)})
        </div>
      )}
      <p className="dash-conf__sub">Cuando el modelo dice…</p>
      <ul className="dash-conf__buckets">
        {m.buckets.map((b) => (
          <li key={b.rango}>
            <span className="dash-conf__rango">{b.rango}</span>
            <div className="dash-conf__barras">
              <span className="dash-conf__barra dash-conf__barra--pred" style={{ width: `${b.predicho * 100}%` }} />
              <span className="dash-conf__barra dash-conf__barra--real" style={{ width: `${b.real * 100}%` }} />
            </div>
            <span className="dash-conf__real">
              pasó <strong>{formatPercent(b.real)}</strong>
            </span>
          </li>
        ))}
      </ul>
      <div className="dash-conf__leyenda">
        <span>
          <i className="dash-conf__dot dash-conf__dot--pred" /> Predicho
        </span>
        <span>
          <i className="dash-conf__dot dash-conf__dot--real" /> Ocurrió de verdad
        </span>
      </div>
    </Card>
  );
}

const NOMBRE_MERCADO_ROI = { "1X2": "Resultado (1X2)", "OVER_UNDER_2.5": "Goles ±2.5", TOTAL: "Todas" };

function signo(x) {
  return `${x > 0 ? "+" : ""}${(x * 100).toFixed(1)}%`;
}

/** ¿Las value bets habrían ganado plata? Simuladas contra la cuota de cierre real de cada partido. */
function RoiHistorico({ backtest }) {
  const roi = backtest?.mercados?.find((x) => x.mercado === "1X2")?.detalle?.roi_value_bets;
  if (!roi?.TOTAL?.total?.n) return null;
  const temporadas = Object.keys(roi.TOTAL.temporadas);
  return (
    <Card title="¿Las value bets ganan plata?">
      <p className="dash-conf__intro">
        Cada value bet que el sistema habría recomendado en temporadas pasadas, apostando lo mismo en cada una contra
        la <strong>cuota de cierre real</strong> (mediana de las casas). Apostar al azar pierde ~8%, el margen de la casa.
      </p>
      <div className="dash-roi">
        <div className="dash-roi__fila dash-roi__fila--cab">
          <span>Mercado</span>
          <span>Apuestas</span>
          <span>ROI</span>
          {temporadas.map((t) => (
            <span key={t}>{t}</span>
          ))}
        </div>
        {Object.entries(roi).map(([m, d]) =>
          d.total.n ? (
            <div key={m} className={`dash-roi__fila ${m === "TOTAL" ? "dash-roi__fila--total" : ""}`}>
              <span>{NOMBRE_MERCADO_ROI[m] ?? m}</span>
              <span>{d.total.n}</span>
              <strong className={d.total.roi >= 0 ? "is-positive" : "is-negative"}>
                {signo(d.total.roi)}
                <small> ±{Math.round(100 / Math.sqrt(d.total.n))}%</small>
              </strong>
              {temporadas.map((t) => {
                const v = d.temporadas[t];
                return (
                  <span key={t} className={v ? (v.roi >= 0 ? "is-positive" : "is-negative") : ""}>
                    {v ? signo(v.roi) : "–"}
                  </span>
                );
              })}
            </div>
          ) : null
        )}
      </div>
      <p className="dash-conf__sub">
        El ± es el margen de error: si el ROI cae dentro, no se puede distinguir de la suerte. Hoy no hay una ventaja
        comprobada sobre la cuota de cierre; el modelo evita la pérdida del margen, pero no le gana al mercado.
      </p>
    </Card>
  );
}

function ListaApuestas({ operaciones, onCambiar, mostrarPnl }) {
  return (
    <ul className="bet-list">
      {operaciones.map((op) => (
        <li key={op.id} className="bet-list__item">
          <PartidoCell partido={op.partido} />
          <div className="bet-list__pick">
            <span className="bet-list__seleccion">{formatSeleccion(op.mercado, op.seleccion)}</span>
            <span className="bet-list__cuota">@ {formatOdds(op.cuota_apostada)}</span>
          </div>
          {mostrarPnl ? (
            <span className={`bet-list__pnl ${Number(op.pnl) >= 0 ? "is-positive" : "is-negative"}`}>
              {op.pnl != null ? formatCurrency(op.pnl) : "-"}
            </span>
          ) : (
            <span className="bet-list__stake">{formatCurrency(op.stake)}</span>
          )}
          <StatusBadge estado={op.estado} />
          <AccionesOperacion operacion={op} onCambiar={onCambiar} />
        </li>
      ))}
    </ul>
  );
}

const ICONO_PATA = { true: "✓", false: "✗" };

function ListaCombinadas({ combinadas, onCambiar, mostrarPnl }) {
  return (
    <ul className="bet-list">
      {combinadas.map((c) => (
        <li key={`c${c.id}`} className="comb-item">
          <div className="comb-item__cabecera">
            <span className="comb-item__tag">Combinada · {c.patas.length} patas</span>
            <span className="comb-item__cuota">@ {formatOdds(c.cuota_combinada)}</span>
            {mostrarPnl ? (
              <span className={`bet-list__pnl ${Number(c.pnl) >= 0 ? "is-positive" : "is-negative"}`}>
                {c.pnl != null ? formatCurrency(c.pnl) : "-"}
              </span>
            ) : (
              <span className="bet-list__stake">
                {formatCurrency(c.stake)} → {formatCurrency(Number(c.stake) * Number(c.cuota_combinada))}
              </span>
            )}
            <StatusBadge estado={c.estado} />
            <AccionesCombinada combinada={c} onCambiar={onCambiar} />
          </div>
          <ul className="comb-item__patas">
            {c.patas.map((p) => {
              const estado = p.prediccion_acertada;
              return (
                <li key={p.id}>
                  <span className={`comb-item__marca comb-item__marca--${estado === null ? "pend" : estado ? "ok" : "no"}`}>
                    {estado === null ? "⏳" : ICONO_PATA[estado]}
                  </span>
                  <PartidoCell partido={p.partido} />
                  <span className="comb-item__pick">{formatSeleccion(p.mercado, p.seleccion_evaluada)}</span>
                  <span className="comb-item__cuota">{p.cuota_mercado ? `@ ${formatOdds(p.cuota_mercado)}` : ""}</span>
                </li>
              );
            })}
          </ul>
        </li>
      ))}
    </ul>
  );
}

const ESTADO_VALOR = {
  RECOMMENDED: "Sugerida",
  ACCEPTED: "Aceptada ✓",
  DISCARDED: "Descartada",
};

function ApuestasConValor({ apuestas, onCambiar }) {
  const [enviando, setEnviando] = useState(null);
  if (!apuestas.length) return null;

  const aceptar = async (opId) => {
    setEnviando(opId);
    try {
      await aceptarOperacion(opId);
      onCambiar();
    } catch {
      alert("No se pudo aceptar la apuesta.");
    } finally {
      setEnviando(null);
    }
  };

  return (
    <Card title="💰 Apuestas con valor (cuota mejor que la probabilidad real)">
      <ul className="valor-lista">
        {apuestas.map((a) => {
          const p = a.partido;
          const estado = a.operacion?.estado;
          return (
            <li key={a.id} className={`valor-item ${estado === "DISCARDED" ? "valor-item--descartada" : ""}`}>
              <div className="valor-item__escudos">
                <TeamCrest equipo={p.equipo_local} className="dash-top__escudo" />
                <TeamCrest equipo={p.equipo_visitante} className="dash-top__escudo" />
              </div>
              <div className="valor-item__texto">
                <strong>{formatSeleccion(a.mercado, a.seleccion)}</strong>
                <span>
                  {p.equipo_local.nombre} vs {p.equipo_visitante.nombre} ·{" "}
                  {new Date(p.fecha_hora).toLocaleString("es-CL", { weekday: "short", day: "numeric", hour: "2-digit", minute: "2-digit" })}
                </span>
              </div>
              <div className="valor-item__numeros">
                <span>
                  <b>{formatPercent(a.probabilidad)}</b> prob.
                </span>
                <span>
                  <b>@ {formatOdds(a.cuota)}</b>
                </span>
                <span className={a.ev >= 0 ? "is-positive" : "is-negative"}>EV {formatPercent(a.ev)}</span>
              </div>
              <div className="valor-item__accion">
                {estado && <span className={`valor-item__estado valor-item__estado--${estado}`}>{ESTADO_VALOR[estado] ?? estado}</span>}
                {a.operacion && ["RECOMMENDED", "DISCARDED"].includes(estado) && (
                  <button type="button" className="cont-btn" disabled={enviando === a.operacion.id} onClick={() => aceptar(a.operacion.id)}>
                    {estado === "DISCARDED" ? "Aceptar igual" : "Aceptar"}
                  </button>
                )}
              </div>
            </li>
          );
        })}
      </ul>
    </Card>
  );
}

export default function Dashboard() {
  const [resumen, setResumen] = useState(null);
  const [pendientes, setPendientes] = useState([]);
  const [resueltas, setResueltas] = useState([]);
  const [combPendientes, setCombPendientes] = useState([]);
  const [combResueltas, setCombResueltas] = useState([]);
  const [valor, setValor] = useState([]);
  const [pronosticos, setPronosticos] = useState([]);
  const [backtest, setBacktest] = useState(null);
  const [temporada, setTemporada] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  const cargar = () =>
    Promise.all([
      getResumenOperaciones(),
      getOperaciones({ estado__in: "RECOMMENDED,ACCEPTED" }),
      getOperaciones({ estado__in: "WON,LOST,VOID" }),
      getCombinadas({ estado__in: "ACCEPTED" }),
      getCombinadas({ estado__in: "WON,LOST,VOID" }),
      getApuestasValor().catch(() => []),
    ])
      .then(([r, p, s, cp, cr, v]) => {
        setValor(v);
        setResumen(r);
        setPendientes(p.results ?? p);
        setResueltas(s.results ?? s);
        setCombPendientes(cp.results ?? cp);
        setCombResueltas(cr.results ?? cr);
      })
      .catch((err) => setError(err.message))
      .finally(() => setLoading(false));

  useEffect(() => {
    cargar();
    getPronosticos().then(setPronosticos).catch(() => setPronosticos([]));
    getBacktest().then(setBacktest).catch(() => setBacktest(null));
    getHistorialPronosticos()
      .then((d) => setTemporada(d.temporada))
      .catch(() => setTemporada(null));
  }, []);

  const pnlPoints = useMemo(() => {
    let acumulado = 0;
    const eventos = [...resueltas, ...combResueltas].sort(
      (a, b) => new Date(a.actualizado_en ?? a.creado_en) - new Date(b.actualizado_en ?? b.creado_en)
    );
    const puntos = eventos.map((op) => {
      acumulado += Number(op.pnl ?? 0);
      return { label: op.actualizado_en ?? op.creado_en, value: acumulado };
    });
    return puntos.length ? [{ label: puntos[0].label, value: 0 }, ...puntos] : puntos;
  }, [resueltas, combResueltas]);

  if (loading) return <p className="page-status">Cargando...</p>;
  if (error) return <p className="page-status page-status--error">Error: {error}</p>;

  return (
    <div className="dashboard-page">
      <header className="page-header">
        <h1>Dashboard</h1>
        <p className="page-header__subtitle">Cómo te va y qué viene.</p>
      </header>

      <EnVivo />

      <Resumen resumen={resumen} pendientes={pendientes.length + combPendientes.length} />

      <div className="dash-grid">
        <Card title="Ganancia acumulada">
          <PnlLineChart points={pnlPoints} />
        </Card>
        <MejoresDeLaFecha pronosticos={pronosticos} />
      </div>

      <ApuestasConValor apuestas={valor} onCambiar={cargar} />

      {pendientes.length + combPendientes.length > 0 && (
        <Card title="Por resolver">
          {combPendientes.length > 0 && <ListaCombinadas combinadas={combPendientes} onCambiar={cargar} />}
          {pendientes.length > 0 && <ListaApuestas operaciones={pendientes} onCambiar={cargar} />}
        </Card>
      )}

      <div className="dash-grid">
        <Card title="Últimos resultados">
          {resueltas.length + combResueltas.length === 0 ? (
            <p className="page-status">Todavía no hay apuestas resueltas.</p>
          ) : (
            <>
              {combResueltas.length > 0 && (
                <ListaCombinadas combinadas={combResueltas.slice(0, 4)} onCambiar={cargar} mostrarPnl />
              )}
              <ListaApuestas operaciones={resueltas.slice(0, 8)} onCambiar={cargar} mostrarPnl />
            </>
          )}
        </Card>
        <Confiabilidad backtest={backtest} temporada={temporada} />
        <RoiHistorico backtest={backtest} />
      </div>
    </div>
  );
}
