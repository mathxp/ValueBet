import { useEffect, useMemo, useState } from "react";

import Card from "../components/Card";
import EnVivo from "../components/EnVivo";
import ChipCompeticion from "../components/ChipCompeticion";
import CombinadasList from "../components/CombinadasList";
import HistorialAciertos from "../components/HistorialAciertos";
import MejorApuestaCard from "../components/MejorApuestaCard";
import PartidoCell from "../components/PartidoCell";
import PronosticoCard from "../components/PronosticoCard";
import TeamCrest from "../components/TeamCrest";
import { getAnalisis, getCombinadas, getPronosticos } from "../services/api";
import { etiquetaPronostico, formatMercado, formatOdds, formatPercent, formatSeleccion } from "../utils/format";

// Igual que LINEAS_OVER_UNDER_VALIDAS en el backend -- un mercado retirado
// (ej. la línea 4.5) no debe poder "ganar" el puesto de mejor apuesta con un
// análisis viejo que ya no se evalúa más.
const MERCADOS_VIGENTES = new Set([
  "1X2",
  "DOBLE_OPORTUNIDAD",
  "OVER_UNDER_0.5",
  "OVER_UNDER_1.5",
  "OVER_UNDER_2.5",
  "OVER_UNDER_3.5",
]);

// Piso de probabilidad para que una recomendación se destaque como "la mejor
// apuesta de la fecha" -- más exigente que PROBABILIDAD_MINIMA_SELECCION del
// backend (que solo exige no perder la mayoría de las veces, ver
// Configuración). Acá el objetivo es otro: no "tiene valor", sino "es una
// apuesta segura" -- more likely than not por un margen claro, no un
// cincuenta y pico que técnicamente pasa el filtro general.
const PROBABILIDAD_MINIMA_DESTACADA = 0.6;

function rangoDias(partidos) {
  const fmt = (d) => d.toLocaleDateString("es-CL", { weekday: "short", day: "numeric", month: "short" });
  const fechas = partidos.map((x) => new Date(x.partido.fecha_hora)).sort((a, b) => a - b);
  const ini = fmt(fechas[0]);
  const fin = fmt(fechas[fechas.length - 1]);
  return ini === fin ? ini : `${ini} – ${fin}`;
}

export default function Predicciones() {
  const [filtro, setFiltro] = useState("Todas");
  const [pronosticos, setPronosticos] = useState([]);
  const [loadingPron, setLoadingPron] = useState(true);
  const [errorPron, setErrorPron] = useState(null);

  const [analisis, setAnalisis] = useState([]);
  const [combinadas, setCombinadas] = useState([]);
  const [loadingRecom, setLoadingRecom] = useState(true);

  useEffect(() => {
    getPronosticos()
      .then(setPronosticos)
      .catch((err) => setErrorPron(err.message))
      .finally(() => setLoadingPron(false));

    // Solo las que tienen valor -- el detalle completo (incluidos los NO BET,
    // para auditar el modelo) y el historial de aceptadas/descartadas viven
    // en Dashboard. Acá la idea es entrar y saber altiro a quién apostarle,
    // no revisar cada mercado que se evaluó.
    getAnalisis({ partido__fecha_hora__gte: new Date().toISOString(), recomendacion: "VALUE_BET" })
      .then((data) => setAnalisis(data.results ?? data))
      .catch(() => setAnalisis([]))
      .finally(() => setLoadingRecom(false));

    getCombinadas({ estado: "RECOMMENDED" })
      .then((d) => setCombinadas(d.results ?? d))
      .catch(() => setCombinadas([]));
  }, []);

  const handleCambiarCombinada = (actualizada) => {
    setCombinadas((actuales) => actuales.filter((c) => c.id !== actualizada.id));
  };

  // Mismo dedupe que antes: si un partido se escaneó varias veces, solo
  // cuenta la versión más reciente de cada mercado.
  const analisisVigente = useMemo(() => {
    const masReciente = new Map();
    for (const a of analisis) {
      if (!MERCADOS_VIGENTES.has(a.mercado)) continue;
      const clave = `${a.partido?.id}|${a.mercado}`;
      const actual = masReciente.get(clave);
      if (!actual || new Date(a.fecha_analisis) > new Date(actual.fecha_analisis)) {
        masReciente.set(clave, a);
      }
    }
    return Array.from(masReciente.values());
  }, [analisis]);

  // La única apuesta que se destaca arriba de todo -- entre las VALUE_BET con
  // probabilidad alta (no cualquiera con valor), la de mejor value_score (EV +
  // calibración + calidad + confianza + estabilidad combinados, ver
  // ml_models/pipelines/quality.py). Prioriza acertar por sobre EV puro.
  const mejorApuesta = useMemo(() => {
    const candidatas = analisisVigente.filter((a) => a.probabilidad_seleccion >= PROBABILIDAD_MINIMA_DESTACADA);
    if (candidatas.length === 0) return null;
    return candidatas.reduce((mejor, actual) => (actual.value_score > mejor.value_score ? actual : mejor));
  }, [analisisVigente]);

  // El resto de las recomendaciones con valor, sin repetir la que ya se
  // destacó arriba -- ordenadas por probabilidad, mismo criterio que la
  // mejor apuesta (tratar de acertar, no perseguir el EV más alto).
  const otrasRecomendaciones = useMemo(() => {
    return analisisVigente
      .filter((a) => a.id !== mejorApuesta?.id)
      .sort((a, b) => b.probabilidad_seleccion - a.probabilidad_seleccion);
  }, [analisisVigente, mejorApuesta]);

  const competiciones = useMemo(
    () => ["Todas", ...new Set(pronosticos.map((x) => x.competicion))],
    [pronosticos]
  );
  const visibles = useMemo(
    () => (filtro === "Todas" ? pronosticos : pronosticos.filter((x) => x.competicion === filtro)),
    [pronosticos, filtro]
  );

  // Agrupa por competición + fecha/ronda ("Fecha 29", "Semifinal · ida"), en orden cronológico.
  const grupos = useMemo(() => {
    const mapa = new Map();
    for (const x of visibles) {
      const clave = `${x.competicion}|${x.etiqueta_fecha}`;
      if (!mapa.has(clave)) mapa.set(clave, { competicion: x.competicion, etiqueta: x.etiqueta_fecha, partidos: [] });
      mapa.get(clave).partidos.push(x);
    }
    return [...mapa.values()].sort(
      (a, b) => new Date(a.partidos[0].partido.fecha_hora) - new Date(b.partidos[0].partido.fecha_hora)
    );
  }, [visibles]);

  // Los 3 pronósticos más probables de los próximos 7 días ("X gana o empata").
  const masSeguros = useMemo(() => {
    const limite = Date.now() + 7 * 24 * 3600 * 1000;
    return visibles
      .filter((x) => new Date(x.partido.fecha_hora).getTime() <= limite)
      .sort((a, b) => b.doble_oportunidad.probabilidad - a.doble_oportunidad.probabilidad)
      .slice(0, 3);
  }, [visibles]);

  return (
    <div className="predicciones-page">
      <header className="page-header">
        <h1>Predicciones</h1>
        <p className="page-header__subtitle">
          Lo más probable de cada partido de las próximas fechas: liga y copas.
        </p>
      </header>

      <EnVivo />

      {competiciones.length > 2 && (
        <div className="filtro-comp" role="tablist">
          {competiciones.map((c) => (
            <button
              key={c}
              role="tab"
              aria-selected={filtro === c}
              className={`filtro-comp__btn ${filtro === c ? "filtro-comp__btn--activo" : ""}`}
              onClick={() => setFiltro(c)}
            >
              {c}
            </button>
          ))}
        </div>
      )}

      {loadingPron && <p className="page-status">Cargando...</p>}
      {errorPron && <p className="page-status page-status--error">Error: {errorPron}</p>}

      {masSeguros.length > 0 && (
        <section>
          <h2 className="seccion-titulo">🔒 Los más seguros de esta semana</h2>
          <div className="pron-top">
            {masSeguros.map((x, i) => (
              <div key={x.partido.id} className="pron-top__item">
                <span className="pron-top__rank">
                  #{i + 1} · {x.competicion === "Liga de Primera" ? x.etiqueta_fecha : `${x.competicion} · ${x.etiqueta_fecha}`}
                </span>
                <div className="pron-top__partido">
                  <TeamCrest equipo={x.partido.equipo_local} />
                  <span>{x.partido.equipo_local.nombre}</span>
                  <span>vs</span>
                  <span>{x.partido.equipo_visitante.nombre}</span>
                  <TeamCrest equipo={x.partido.equipo_visitante} />
                </div>
                <span className="pron-top__pick">{etiquetaPronostico(x.doble_oportunidad, x.partido)}</span>
                <span className="pron-top__prob">{formatPercent(x.doble_oportunidad.probabilidad)}</span>
              </div>
            ))}
          </div>
        </section>
      )}

      {!loadingRecom && mejorApuesta && <MejorApuestaCard analisis={mejorApuesta} />}

      {!loadingPron && !errorPron && (
        <section className="pron-fechas">
          {grupos.length === 0 ? (
            <p className="page-status">No hay partidos próximos con pronóstico todavía.</p>
          ) : (
            grupos.map((g) => (
              <div key={`${g.competicion}|${g.etiqueta}`} className="pron-fecha">
                <header className="pron-fecha__cabecera">
                  <ChipCompeticion nombre={g.competicion} />
                  <h2 className="pron-fecha__titulo">{g.etiqueta}</h2>
                  <span className="pron-fecha__rango">
                    {rangoDias(g.partidos)} · {g.partidos.length} {g.partidos.length === 1 ? "partido" : "partidos"}
                  </span>
                </header>
                <div className="pron-grid">
                  {g.partidos.map((x) => (
                    <PronosticoCard key={x.partido.id} pronostico={x} />
                  ))}
                </div>
              </div>
            ))
          )}
          <p className="pron-nota">
            Probabilidades calibradas con los resultados reales de temporadas anteriores. Son
            estimaciones, no certezas: el fútbol siempre tiene sorpresas.
          </p>
        </section>
      )}

      <HistorialAciertos />

      {!loadingRecom && otrasRecomendaciones.length > 0 && (
        <Card title="Apuestas con valor (cuota mejor que la probabilidad real)">
          <div className="recom-simple-list">
            {otrasRecomendaciones.map((a) => (
              <div key={a.id} className="recom-simple-item">
                <PartidoCell partido={a.partido} />
                <div className="recom-simple-item__pick">
                  <span className="recom-simple-item__seleccion">
                    {formatSeleccion(a.mercado, a.seleccion_evaluada)}
                  </span>
                  <span className="recom-simple-item__mercado">
                    {formatMercado(a.mercado)} · {a.partido.equipo_local.nombre} vs {a.partido.equipo_visitante.nombre}
                  </span>
                </div>
                <div className="recom-simple-item__numeros">
                  <span>{formatPercent(a.probabilidad_seleccion)}</span>
                  <span>{formatOdds(a.cuota_mercado)}</span>
                </div>
              </div>
            ))}
          </div>
        </Card>
      )}

      {!loadingRecom && combinadas.length > 0 && (
        <Card title="Combinadas sugeridas">
          <CombinadasList combinadas={combinadas} onCambiarCombinada={handleCambiarCombinada} />
        </Card>
      )}
    </div>
  );
}
