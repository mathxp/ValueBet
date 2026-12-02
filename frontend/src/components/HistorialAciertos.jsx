import { useEffect, useState } from "react";

import ChipCompeticion from "./ChipCompeticion";
import { getHistorialPronosticos } from "../services/api";
import { formatPercent } from "../utils/format";
import "./HistorialAciertos.css";

const PICK_TEXTO = {
  LOCAL: "Local",
  EMPATE: "Empate",
  VISITANTE: "Visita",
  "1X": "Local o empate",
  X2: "Visita o empate",
  12: "Sin empate",
};

function Fecha({ g }) {
  const [abierta, setAbierta] = useState(false);
  const pct = g.aciertos_seguro / g.partidos;
  return (
    <li className="hist-fecha">
      <button type="button" className="hist-fecha__fila" onClick={() => setAbierta((v) => !v)} aria-expanded={abierta}>
        <ChipCompeticion nombre={g.competicion} />
        <span className="hist-fecha__nombre">
          {g.etiqueta_fecha}
          {g.reconstruido && (
            <span
              className="hist-fecha__tag"
              title="Calculado después, con el modelo usando solo partidos anteriores a cada uno"
            >
              reconstruido
            </span>
          )}
        </span>
        <span className="hist-fecha__dato">
          <strong>
            {g.aciertos_seguro}/{g.partidos}
          </strong>{" "}
          más seguro
        </span>
        <span className="hist-fecha__dato hist-fecha__dato--sec">
          {g.aciertos_1x2}/{g.partidos} resultado
        </span>
        <span className="hist-fecha__barra" aria-hidden="true">
          <span style={{ width: `${pct * 100}%` }} />
        </span>
      </button>
      {abierta && (
        <ul className="hist-detalle">
          {g.detalle.map((d, i) => (
            <li key={i}>
              <span className="hist-detalle__partido">
                {d.local} <strong>{d.marcador}</strong> {d.visitante}
              </span>
              <span className={`hist-detalle__pick ${d.acierto_seguro ? "ok" : "no"}`}>
                {d.acierto_seguro ? "✓" : "✗"} {PICK_TEXTO[d.pick_seguro] ?? d.pick_seguro}
              </span>
              <span className={`hist-detalle__pick ${d.acierto_1x2 ? "ok" : "no"}`}>
                {d.acierto_1x2 ? "✓" : "✗"} {PICK_TEXTO[d.pick_1x2] ?? d.pick_1x2}
              </span>
            </li>
          ))}
        </ul>
      )}
    </li>
  );
}

function Kpi({ valor, base, label, regla }) {
  const dif = base == null ? null : valor - base;
  const estado = dif == null ? "" : dif > 0.005 ? "gana" : dif < -0.005 ? "pierde" : "empata";
  return (
    <div>
      <span className="hist-kpis__label">{label}</span>
      <span className="hist-kpis__valor">{formatPercent(valor)}</span>
      {base != null && (
        <span className={`hist-kpis__base hist-kpis__base--${estado}`}>
          {regla}: {formatPercent(base)}
          <b>
            {dif > 0 ? "+" : ""}
            {(dif * 100).toFixed(1)} pts
          </b>
        </span>
      )}
    </div>
  );
}

export default function HistorialAciertos() {
  const [datos, setDatos] = useState(null);

  useEffect(() => {
    getHistorialPronosticos()
      .then(setDatos)
      .catch(() => setDatos(null));
  }, []);

  if (!datos || !datos.fechas?.length) return null;
  const t = datos.temporada;

  return (
    <section className="hist">
      <h2 className="seccion-titulo">📊 ¿Cómo nos fue?</h2>
      {t?.partidos > 0 && (
        <>
          <p className="hist-intro">
            Liga {t.anio} · {t.partidos} partidos. Al lado de cada acierto va el de la regla más simple posible: si
            el modelo no le gana, ese número no dice mucho.
          </p>
          <div className="hist-kpis">
            <Kpi valor={t.acierto_seguro} base={t.baseline?.acierto_seguro} label="más seguro" regla="siempre local o empate" />
            <Kpi valor={t.acierto_1x2} base={t.baseline?.acierto_1x2} label="resultado (1X2)" regla="siempre local" />
            <Kpi valor={t.acierto_goles} base={t.baseline?.acierto_goles} label="goles (±2.5)" regla="siempre más de 2.5" />
          </div>
          {t.competiciones
            ?.filter((c) => c.competicion !== t.competicion && c.partidos > 0)
            .map((c) => (
              <p key={c.competicion} className="hist-copa">
                <ChipCompeticion nombre={c.competicion} /> {c.partidos} partidos: más seguro{" "}
                {formatPercent(c.acierto_seguro)} (regla {formatPercent(c.baseline.acierto_seguro)}) · resultado{" "}
                {formatPercent(c.acierto_1x2)} (regla {formatPercent(c.baseline.acierto_1x2)}). Aparte porque las copas
                mezclan divisiones y llaves de ida y vuelta.
              </p>
            ))}
        </>
      )}
      <ul className="hist-lista">
        {datos.fechas.map((g) => (
          <Fecha key={`${g.competicion}|${g.etiqueta_fecha}|${g.temporada}`} g={g} />
        ))}
      </ul>
      <p className="pron-nota">
        &quot;Reconstruido&quot;: pronóstico calculado después del partido, con el modelo usando solo los partidos
        jugados antes de cada uno. Desde ahora cada pronóstico se guarda antes de que empiece el partido.
      </p>
    </section>
  );
}
