import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";

import ChipCompeticion from "../components/ChipCompeticion";
import TeamCrest from "../components/TeamCrest";
import { getOpcionesApuesta, registrarApuesta } from "../services/api";
import { formatCurrency, formatPercent } from "../utils/format";
import "./MisApuestas.css";

const MERCADOS = [
  { mercado: "1X2", titulo: "Resultado", sel: [["LOCAL", "Local"], ["EMPATE", "Empate"], ["VISITANTE", "Visita"]] },
  { mercado: "DOBLE_OPORTUNIDAD", titulo: "Doble oportunidad", sel: [["1X", "Local o empate"], ["X2", "Visita o empate"], ["12", "Sin empate"]] },
  { mercado: "OVER_UNDER_2.5", titulo: "Goles 2.5", sel: [["OVER", "Más de 2.5"], ["UNDER", "Menos de 2.5"]] },
];
const MAS_LINEAS = [
  { mercado: "OVER_UNDER_1.5", titulo: "Goles 1.5", sel: [["OVER", "Más de 1.5"], ["UNDER", "Menos de 1.5"]] },
  { mercado: "OVER_UNDER_3.5", titulo: "Goles 3.5", sel: [["OVER", "Más de 3.5"], ["UNDER", "Menos de 3.5"]] },
];

function textoSeleccion(mercado, sel, partido) {
  const l = partido.equipo_local.nombre;
  const v = partido.equipo_visitante.nombre;
  const t = {
    "1X2": { LOCAL: `Gana ${l}`, EMPATE: "Empate", VISITANTE: `Gana ${v}` },
    DOBLE_OPORTUNIDAD: { "1X": `${l} o empate`, X2: `${v} o empate`, 12: "No hay empate" },
  }[mercado];
  if (t) return t[sel];
  const linea = mercado.replace("OVER_UNDER_", "");
  return sel === "OVER" ? `Más de ${linea} goles` : `Menos de ${linea} goles`;
}

const num = (v) => {
  const n = parseFloat(String(v ?? "").replace(",", "."));
  return Number.isFinite(n) && n > 0 ? n : null;
};

function Partido({ x, elegida, onElegir }) {
  const [masLineas, setMasLineas] = useState(false);
  const p = x.partido;
  const fecha = new Date(p.fecha_hora);
  const jugado = p.estado === "FINISHED";
  return (
    <article className={`ap-partido ${elegida ? "ap-partido--elegido" : ""}`}>
      <header className="ap-partido__cabecera">
        <div className="ap-partido__equipos">
          <TeamCrest equipo={p.equipo_local} className="ap-escudo" />
          <strong>{p.equipo_local.nombre}</strong>
          {jugado ? (
            <span className="ap-partido__marcador">
              {p.resultado.local}-{p.resultado.visitante}
            </span>
          ) : (
            <span className="ap-partido__vs">vs</span>
          )}
          <strong>{p.equipo_visitante.nombre}</strong>
          <TeamCrest equipo={p.equipo_visitante} className="ap-escudo" />
        </div>
        <span className="ap-partido__fecha">
          {fecha.toLocaleString("es-CL", { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })}
        </span>
      </header>
      {[...MERCADOS, ...(masLineas ? MAS_LINEAS : [])].map((m) => (
        <div key={m.mercado} className="ap-mercado">
          <span className="ap-mercado__titulo">{m.titulo}</span>
          <div className="ap-mercado__opciones">
            {m.sel.map(([sel, label]) => {
              const prob = x.probabilidades[m.mercado]?.[sel];
              const activa = elegida?.mercado === m.mercado && elegida?.seleccion === sel;
              return (
                <button
                  key={sel}
                  type="button"
                  className={`ap-opcion ${activa ? "ap-opcion--activa" : ""}`}
                  onClick={() => onElegir(x, m.mercado, sel)}
                >
                  <span>{label}</span>
                  <b>{prob != null ? formatPercent(prob) : "–"}</b>
                </button>
              );
            })}
          </div>
        </div>
      ))}
      <button type="button" className="cont-link" onClick={() => setMasLineas((v) => !v)}>
        {masLineas ? "Menos opciones" : "+ Más líneas de goles (1.5 / 3.5)"}
      </button>
    </article>
  );
}

function Boleto({ patas, onQuitar, onCuota, onLimpiar, onRegistrado }) {
  const [cuotaTotal, setCuotaTotal] = useState("");
  const [stake, setStake] = useState("");
  const [enviando, setEnviando] = useState(false);
  const [mensaje, setMensaje] = useState(null);

  const esCombinada = patas.length > 1;
  const prob = patas.reduce((acc, p) => acc * (p.prob ?? 0), 1);
  const productoCuotas = patas.every((p) => num(p.cuota)) ? patas.reduce((a, p) => a * num(p.cuota), 1) : null;
  const cuota = num(cuotaTotal) ?? productoCuotas;
  const monto = num(stake);
  const ev = cuota ? prob * cuota - 1 : null;

  const enviar = async () => {
    setEnviando(true);
    setMensaje(null);
    try {
      const r = await registrarApuesta({
        patas: patas.map((p) => ({ partido_id: p.partido.id, mercado: p.mercado, seleccion: p.seleccion, cuota: num(p.cuota) })),
        cuota_total: num(cuotaTotal),
        stake: monto,
      });
      const estado = { WON: "y ya salió GANADA 🎉", LOST: "y ya salió perdida", ACCEPTED: "— se resolverá sola con el resultado" }[r.estado] ?? "";
      setMensaje({ ok: true, texto: `Apuesta registrada ${estado}` });
      setCuotaTotal("");
      setStake("");
      onRegistrado();
    } catch (e) {
      setMensaje({ ok: false, texto: e.response?.data?.detail ?? "No se pudo registrar la apuesta." });
    } finally {
      setEnviando(false);
    }
  };

  return (
    <aside className="ap-boleto">
      <header className="ap-boleto__cabecera">
        <h2>🎟️ Boleto {esCombinada && <span className="ap-boleto__tag">Combinada · {patas.length}</span>}</h2>
        {patas.length > 0 && (
          <button type="button" className="cont-link" onClick={onLimpiar}>
            Limpiar
          </button>
        )}
      </header>

      {patas.length === 0 ? (
        <p className="ap-boleto__vacio">
          Toca una opción de cualquier partido para agregarla. Con dos o más arma una combinada.
        </p>
      ) : (
        <ul className="ap-boleto__patas">
          {patas.map((p) => (
            <li key={p.partido.id}>
              <div className="ap-boleto__pata">
                <strong>{textoSeleccion(p.mercado, p.seleccion, p.partido)}</strong>
                <span>
                  {p.partido.equipo_local.nombre} vs {p.partido.equipo_visitante.nombre} · modelo{" "}
                  {p.prob != null ? formatPercent(p.prob) : "–"}
                </span>
              </div>
              <input
                className="ap-input ap-input--cuota"
                inputMode="decimal"
                placeholder="cuota"
                value={p.cuota ?? ""}
                onChange={(e) => onCuota(p.partido.id, e.target.value)}
                aria-label="Cuota de esta selección"
              />
              <button type="button" className="ap-boleto__quitar" onClick={() => onQuitar(p.partido.id)} aria-label="Quitar">
                ×
              </button>
            </li>
          ))}
        </ul>
      )}

      {patas.length > 0 && (
        <>
          {esCombinada && (
            <label className="ap-campo">
              <span>Cuota total de la combinada {productoCuotas ? "(opcional)" : ""}</span>
              <input
                className="ap-input"
                inputMode="decimal"
                placeholder={productoCuotas ? productoCuotas.toFixed(2) : "ej: 4,13"}
                value={cuotaTotal}
                onChange={(e) => setCuotaTotal(e.target.value)}
              />
            </label>
          )}
          <label className="ap-campo">
            <span>Monto apostado</span>
            <input className="ap-input" inputMode="numeric" placeholder="ej: 3000" value={stake} onChange={(e) => setStake(e.target.value)} />
          </label>

          <div className="ap-resumen">
            <div>
              <span>Probabilidad del modelo</span>
              <b>{formatPercent(prob)}</b>
            </div>
            <div>
              <span>Cuota</span>
              <b>{cuota ? cuota.toFixed(2) : "–"}</b>
            </div>
            <div>
              <span>La cuota implica</span>
              <b>{cuota ? formatPercent(1 / cuota) : "–"}</b>
            </div>
            <div>
              <span>Si gana cobras</span>
              <b>{cuota && monto ? formatCurrency(cuota * monto) : "–"}</b>
            </div>
          </div>
          {ev != null && (
            <p className={`ap-veredicto ${ev > 0 ? "ap-veredicto--valor" : "ap-veredicto--sin"}`}>
              {ev > 0
                ? `✅ Tiene valor: el modelo le da más chance (${formatPercent(prob)}) de la que paga la cuota (${formatPercent(1 / cuota)}). EV ${formatPercent(ev)}.`
                : `⚠️ Sin valor: la cuota paga menos de lo que el modelo cree que vale (EV ${formatPercent(ev)}). Igual puedes registrarla.`}
            </p>
          )}
          <button
            type="button"
            className="ap-registrar"
            disabled={enviando || !monto || !cuota}
            onClick={enviar}
          >
            {enviando ? "Registrando…" : "Registrar apuesta"}
          </button>
        </>
      )}
      {mensaje && (
        <p className={`ap-mensaje ${mensaje.ok ? "ap-mensaje--ok" : "ap-mensaje--error"}`}>
          {mensaje.texto}
          {mensaje.ok && (
            <>
              {" "}
              · <Link to="/dashboard">Ver en el Dashboard</Link>
            </>
          )}
        </p>
      )}
    </aside>
  );
}

export default function MisApuestas() {
  const [opciones, setOpciones] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [patas, setPatas] = useState([]);

  const cargar = () =>
    getOpcionesApuesta()
      .then(setOpciones)
      .catch((e) => setError(e.message))
      .finally(() => setLoading(false));

  useEffect(() => {
    cargar();
  }, []);

  const grupos = useMemo(() => {
    const proximos = new Map();
    const jugados = [];
    for (const x of opciones) {
      if (x.partido.estado === "FINISHED") {
        jugados.push(x);
        continue;
      }
      const clave = `${x.competicion}|${x.etiqueta_fecha}`;
      if (!proximos.has(clave)) proximos.set(clave, { competicion: x.competicion, etiqueta: x.etiqueta_fecha, partidos: [] });
      proximos.get(clave).partidos.push(x);
    }
    return { proximos: [...proximos.values()], jugados: jugados.reverse() };
  }, [opciones]);

  const elegir = (x, mercado, seleccion) => {
    setPatas((actuales) => {
      const otra = actuales.find((p) => p.partido.id === x.partido.id);
      if (otra && otra.mercado === mercado && otra.seleccion === seleccion) {
        return actuales.filter((p) => p.partido.id !== x.partido.id);
      }
      const nueva = { partido: x.partido, mercado, seleccion, prob: x.probabilidades[mercado]?.[seleccion], cuota: "" };
      return otra ? actuales.map((p) => (p.partido.id === x.partido.id ? nueva : p)) : [...actuales, nueva];
    });
  };

  const elegidaDe = (id) => patas.find((p) => p.partido.id === id);

  return (
    <div className="apuestas-page">
      <header className="page-header">
        <h1>Mis apuestas</h1>
        <p className="page-header__subtitle">
          Registra lo que apostaste (simple o combinada). El sistema te dice la probabilidad real según el modelo y si la
          cuota tiene valor, y después la marca ganada o perdida solo.
        </p>
      </header>

      {loading && <p className="page-status">Cargando partidos…</p>}
      {error && <p className="page-status page-status--error">Error: {error}</p>}

      <div className="ap-layout">
        <div className="ap-lista">
          {grupos.proximos.map((g) => (
            <section key={`${g.competicion}|${g.etiqueta}`} className="ap-grupo">
              <header className="pron-fecha__cabecera">
                <ChipCompeticion nombre={g.competicion} />
                <h2 className="pron-fecha__titulo">{g.etiqueta}</h2>
              </header>
              {g.partidos.map((x) => (
                <Partido key={x.partido.id} x={x} elegida={elegidaDe(x.partido.id)} onElegir={elegir} />
              ))}
            </section>
          ))}
          {grupos.jugados.length > 0 && (
            <section className="ap-grupo">
              <header className="pron-fecha__cabecera">
                <h2 className="pron-fecha__titulo">Ya jugados (últimos 3 días)</h2>
                <span className="pron-fecha__rango">para registrar apuestas que ya hiciste</span>
              </header>
              {grupos.jugados.map((x) => (
                <Partido key={x.partido.id} x={x} elegida={elegidaDe(x.partido.id)} onElegir={elegir} />
              ))}
            </section>
          )}
        </div>

        <Boleto
          patas={patas}
          onQuitar={(id) => setPatas((ps) => ps.filter((p) => p.partido.id !== id))}
          onCuota={(id, v) => setPatas((ps) => ps.map((p) => (p.partido.id === id ? { ...p, cuota: v } : p)))}
          onLimpiar={() => setPatas([])}
          onRegistrado={() => setPatas([])}
        />
      </div>
    </div>
  );
}
