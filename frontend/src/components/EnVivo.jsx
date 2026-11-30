import { useEffect, useState } from "react";

import { getEnVivo } from "../services/api";
import "./EnVivo.css";

const INTERVALO_MS = 60 * 1000;

function Equipo({ e, ganador }) {
  return (
    <div className={`vivo-equipo ${ganador ? "vivo-equipo--gana" : ""}`}>
      {e.logo ? <img src={e.logo} alt="" /> : <span className="vivo-equipo__sin" />}
      <span className="vivo-equipo__nombre">{e.nombre}</span>
      <span className="vivo-equipo__goles">{e.goles ?? "–"}</span>
    </div>
  );
}

/** Franja con los partidos de hoy: en vivo (se refresca cada minuto), por jugar y terminados. */
export default function EnVivo() {
  const [datos, setDatos] = useState(null);

  useEffect(() => {
    let activo = true;
    const cargar = () =>
      getEnVivo()
        .then((d) => activo && setDatos(d))
        .catch(() => {});
    cargar();
    const id = setInterval(cargar, INTERVALO_MS);
    return () => {
      activo = false;
      clearInterval(id);
    };
  }, []);

  if (!datos?.partidos?.length) return null;

  return (
    <section className="vivo" aria-label="Partidos de hoy">
      <header className="vivo__cabecera">
        {datos.hay_en_vivo ? (
          <span className="vivo__live">
            <i /> EN VIVO
          </span>
        ) : (
          <span className="vivo__titulo">Partidos de hoy</span>
        )}
        <span className="vivo__nota">se actualiza cada minuto</span>
      </header>
      <div className="vivo__lista">
        {datos.partidos.map((p) => {
          const gl = Number(p.local.goles);
          const gv = Number(p.visita.goles);
          const jugado = p.estado !== "pre";
          const hora = new Date(p.inicio).toLocaleTimeString("es-CL", { hour: "2-digit", minute: "2-digit" });
          return (
            <article key={p.id} className={`vivo-partido vivo-partido--${p.estado}`}>
              <div className="vivo-partido__estado">
                <span>{p.competicion === "Liga de Primera" ? "Liga" : p.competicion}</span>
                <b>{p.estado === "pre" ? hora : p.detalle}</b>
              </div>
              <Equipo e={jugado ? p.local : { ...p.local, goles: null }} ganador={p.estado === "post" && gl > gv} />
              <Equipo e={jugado ? p.visita : { ...p.visita, goles: null }} ganador={p.estado === "post" && gv > gl} />
            </article>
          );
        })}
      </div>
    </section>
  );
}
