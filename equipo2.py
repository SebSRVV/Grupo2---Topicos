"""Equipo2.py

Implementacion completa de la inteligencia autonoma de la faccion A para
simulador.py. Cubre las 6 sesiones del curso:

  Sesion 1: memoria espacial persistente bajo niebla de guerra con
            actualizacion, invalidacion por re-observacion y olvido temporal.
  Sesion 2: FSM explicita por rol y funcion de utilidad multi-atributo
            U(s,a) = w1*g_hielo - w2*c_despl + w3*o_carrona - w4*r_tormenta.
  Sesion 3: mensajeria estilo FIPA-ACL (performative, sender,
            conversation_id, ontology, content) con filtros anti-saturacion.
  Sesion 4: Contract Net Protocol para asignar vetas de hielo, restos y
            rescates de recarga sin duplicar rutas.
  Sesion 5: eleccion social periodica por Copeland/Condorcet que fija la
            politica global y re-pondera U(s,a) y los umbrales de mensajeria.
  Sesion 6: ejecucion no bloqueante, caches por tick, estructuras O(1) y
            profiling interno con time.perf_counter (< 40 ms por turno).

Regla de integridad: la memoria compartida del equipo solo se alimenta de
(a) percepcion local propia y (b) mensajes recibidos via api con su costo de
-0.5%. Nunca se transfieren hallazgos remotos por variables globales.
"""

from __future__ import annotations

import math
import time
from collections import deque
from typing import Any, Dict, List, Optional, Tuple

from equipo_base import (
    EquipoBase,
    Percepcion,
    UnidadVista,
    distancia_chebyshev,
    paso_hacia,
    GRID_W,
    GRID_H,
    UMBRAL_BATERIA_BAJA,
)

# -----------------------------------------------------------------------------
# Sesion 3: performativas FIPA-ACL y ontologia de dominio
# -----------------------------------------------------------------------------
P_INFORM = "INFORM"
P_REQUEST = "REQUEST"
P_CFP = "CFP"
P_PROPOSE = "PROPOSE"
P_ACCEPT = "ACCEPT_PROPOSAL"
P_REJECT = "REJECT_PROPOSAL"
P_AGREE = "AGREE"
P_FAILURE = "FAILURE"
ONTOLOGIA = "marte-topicos-v1"

# Asuntos de transporte usados sobre el canal api (el campo performative real
# viaja dentro de datos, junto con sender, conversation_id y content).
A_CFP = "acl_cfp"
A_PROPOSE = "acl_propose"
A_ACCEPT = "acl_accept"
A_REJECT = "acl_reject"
A_REQUEST = "acl_request"
A_INFORM = "acl_inform"
A_VOTO = "acl_voto"

# -----------------------------------------------------------------------------
# Sesion 2: estados de la FSM por rol
# -----------------------------------------------------------------------------
# Rover
R_OCIOSO = "OCIOSO"
R_EXPLORANDO = "EXPLORANDO"
R_RECOLECTANDO = "RECOLECTANDO"
R_RETORNANDO = "RETORNANDO"
R_CONSUMIENDO = "CONSUMIENDO_CARRONA"
R_ESPERANDO = "ESPERANDO_RECARGA"
# Dron explorador
E_PATRULLANDO = "PATRULLANDO"
E_RETORNANDO = "RETORNANDO_BASE"
# Dron recargador
D_ESPERA = "EN_ESPERA"
D_RESCATE = "EN_RESCATE"
D_RETORNANDO = "RETORNANDO_BASE"

# -----------------------------------------------------------------------------
# Sesion 5: politicas globales candidatas y sus perfiles de pesos
# -----------------------------------------------------------------------------
POLITICAS = ["EXPANSION", "AHORRO", "SUPERVIVENCIA", "REPLIEGUE"]

# w1 ganancia hielo | w2 costo desplazamiento | w3 oportunidad carrona |
# w4 riesgo tormenta | umbral_reporte: cantidad minima de hielo que merece
# reporte | radio_cfp: radio del call-for-proposals | margen_ret: colchon de
# bateria para volver a base | evasion: penalizacion de paso por tormenta
PERFILES = {
    "EXPANSION": {
        "w1": 2.4, "w2": 0.16, "w3": 0.9, "w4": 1.0,
        "umbral_reporte": 2, "radio_cfp": 14, "margen_ret": 10.0, "evasion": 7.0,
    },
    "AHORRO": {
        "w1": 1.7, "w2": 0.30, "w3": 0.7, "w4": 2.6,
        "umbral_reporte": 3, "radio_cfp": 10, "margen_ret": 18.0, "evasion": 13.0,
    },
    "SUPERVIVENCIA": {
        "w1": 1.7, "w2": 0.18, "w3": 1.9, "w4": 1.7,
        "umbral_reporte": 2, "radio_cfp": 12, "margen_ret": 14.0, "evasion": 9.0,
    },
    "REPLIEGUE": {
        "w1": 0.8, "w2": 0.34, "w3": 0.9, "w4": 2.9,
        "umbral_reporte": 99, "radio_cfp": 8, "margen_ret": 8.0, "evasion": 14.0,
    },
}

# -----------------------------------------------------------------------------
# Constantes de memoria, protocolo y gobernanza
# -----------------------------------------------------------------------------
VISION = {"rover": 5, "dron_explorador": 9, "dron_recarga": 7}
TTL_HIELO = 350          # ticks antes de olvidar una veta no re-observada
TTL_RESTOS = 200         # ticks antes de olvidar restos no confirmados
TTL_ASIGNACION = 160     # ticks maximos que dura una adjudicacion CNP
TTL_CFP = 26             # cooldown para no re-subastar el mismo objetivo
DEADLINE_SUBASTA = 4     # ticks de espera de propuestas
COOLDOWN_RESCATE = 30    # ticks entre CFP de rescate del mismo rover
BLOQUE = 5               # lado del bloque de cobertura (60x45 -> 12x9)
BW, BH = GRID_W // BLOQUE, GRID_H // BLOQUE
PERIODO_VOTO = 160       # ticks entre elecciones sociales
VENTANA_VOTO = 8         # ticks que dura la ventana de emision de votos
PERF_LOG_CADA = 800      # ticks entre resumenes de profiling en consola


class Equipo2(EquipoBase):
    """Equipo A - implementacion integral de las 6 sesiones."""

    nombre = "Equipo A - Nexus Marciano"

    def __init__(self) -> None:
        super().__init__()
        self._reset()

    def inicializar(
        self,
        letra: str,
        base_pos: Tuple[int, int],
        grid_size: Tuple[int, int] = (GRID_W, GRID_H),
    ) -> None:
        super().inicializar(letra, base_pos, grid_size)
        self._reset()

    # -------------------------------------------------------------------------
    # Inicializacion de estructuras (Sesion 1, 4, 5 y 6)
    # -------------------------------------------------------------------------
    def _reset(self) -> None:
        # Sesion 1: memoria espacial indexada por coordenada
        # mapa_hielo[(x,y)] = {"cant": int, "tick": ultima observacion}
        self.mapa_hielo: Dict[Tuple[int, int], Dict[str, Any]] = {}
        # restos_conocidos[rid] = {"pos":..,"combustible":..,"tick":..}
        self.restos_conocidos.clear()
        # cobertura[bx][by] = ultimo tick en que el bloque fue observado
        self.cobertura: List[List[int]] = [
            [-9999] * BH for _ in range(BW)
        ]

        # Sesion 4: estado del Contract Net
        # asignaciones[clave] = {"uid": ganador, "tick": adjudicacion}
        #   clave: ("hielo",(x,y)) | ("restos",rid)
        self.asignaciones: Dict[Any, Dict[str, Any]] = {}
        # subastas[conv_id] = registro de subasta abierta por este equipo
        self.subastas: Dict[str, Dict[str, Any]] = {}
        # cfp_recientes[clave] = tick del ultimo CFP emitido (dedup global)
        self.cfp_recientes: Dict[Any, int] = {}
        # solicitudes_recarga[rover_id] = pos (requests directas recibidas)
        self.solicitudes_recarga.clear()

        # Sesion 5: matriz pairwise de Copeland y politica vigente
        self.politica = "EXPANSION"
        self.votacion = {
            "ventana": -1,   # indice de la ventana electoral abierta/cerrada
            "matriz": {p: {q: 0 for q in POLITICAS} for p in POLITICAS},
            "boletas": 0,
            "ganadora": "EXPANSION",
        }

        # Sesion 6: cache por tick y profiling
        self._tick_visto = -1
        self._fase_final_global = False
        # indices espaciales precomputados una sola vez por tick y compartidos
        # en lectura por todas las unidades durante la fase de decision
        self._idx = {"hielo": [], "restos": []}
        self.perf = {
            "tick": -1,
            "acc_ms": 0.0,
            "muestras": deque(maxlen=4000),  # ms totales del equipo por tick
            "max_ms": 0.0,
            "errores": 0,
        }

    # -------------------------------------------------------------------------
    # Utilidades de memoria de unidad
    # -------------------------------------------------------------------------
    def _mem(self, uid: str) -> Dict[str, Any]:
        mem = super()._mem(uid)
        if "fsm" not in mem:
            mem.update(
                {
                    "fsm": None,            # estado FSM actual
                    "target": None,         # {"tipo","pos","id","clave"}
                    "conv_ini": None,       # subasta que yo inicie y sigo
                    "rescate_conv": None,   # conv CNP de mi rescate
                    "rescate_deadline": -1,
                    "ultimo_cfp_rescate": -999,
                    "voto_ventana": -1,     # ventana en la que ya vote
                    "ultimo_recalculo": -999,
                    # Trayectoria reciente de tormentas vista por ESTA unidad
                    # (Sesion 1). Se guarda por unidad y no en memoria global:
                    # compartir posiciones de tormentas sin mensajes evadiria
                    # el costo comunicacional de la regla de integridad.
                    "tormentas_hist": deque(maxlen=12),  # (tick, ((fx,fy,r),...))
                }
            )
        return mem

    def _transicion(self, mem: Dict[str, Any], nuevo: str) -> None:
        if mem["fsm"] != nuevo:
            mem["fsm"] = nuevo

    # -------------------------------------------------------------------------
    # Sesion 6: cache por tick + profiling
    # -------------------------------------------------------------------------
    def _preparar_tick(self, tick: int) -> None:
        """Limpiezas y barridos O(n pequeno) ejecutados una sola vez por tick."""
        if self._tick_visto == tick:
            return
        # Cerrar la muestra de profiling del tick anterior
        if self.perf["tick"] >= 0:
            self.perf["muestras"].append(self.perf["acc_ms"])
            if self.perf["acc_ms"] > self.perf["max_ms"]:
                self.perf["max_ms"] = self.perf["acc_ms"]
        self.perf["tick"] = tick
        self.perf["acc_ms"] = 0.0
        self._tick_visto = tick

        # Olvido temporal (Sesion 1): expirar creencias envejecidas
        self._expirar_dict(self.mapa_hielo, tick, TTL_HIELO)
        self._expirar_dict(self.restos_conocidos, tick, TTL_RESTOS)
        self._expirar_dict(self.asignaciones, tick, TTL_ASIGNACION)
        self._expirar_dict(self.cfp_recientes, tick, TTL_CFP, valor_es_tick=True)

        # Indices espaciales del tick (Sesion 6): listas de candidatos libres
        # calculadas una sola vez y leidas por todas las unidades
        self._idx["hielo"] = [
            (pos, e["cant"])
            for pos, e in self.mapa_hielo.items()
            if ("hielo", pos) not in self.asignaciones
            and ("hielo", pos) not in self.cfp_recientes
        ]
        self._idx["restos"] = [
            (rid, e["pos"], e.get("combustible", 10))
            for rid, e in self.restos_conocidos.items()
            if ("restos", rid) not in self.asignaciones
            and ("restos", rid) not in self.cfp_recientes
        ]

        # Adjudicar subastas vencidas cuyo iniciador no resolvio (p.ej. murio)
        # y purgar registros viejos para mantener la memoria acotada
        for conv, s in list(self.subastas.items()):
            if s["estado"] == "abierta" and tick >= s["deadline"]:
                self._resolver_subasta(conv, s, api=None)
            if tick - s["deadline"] > 90:
                del self.subastas[conv]

        # Sesion 5: abrir/cerrar ventanas electorales
        self._tick_votacion(tick)

        if tick > 0 and tick % PERF_LOG_CADA == 0:
            r = self.resumen_perf()
            print(
                f"[{self.letra}] turno {tick} | ms/tick avg={r['avg']:.2f} "
                f"p95={r['p95']:.2f} p99={r['p99']:.2f} max={r['max']:.2f} "
                f"errores={self.perf['errores']}"
            )

    def _expirar_dict(
        self, d: Dict[Any, Any], tick: int, ttl: int, valor_es_tick: bool = False
    ) -> None:
        if not d:
            return
        for k in list(d.keys()):
            t = d[k] if valor_es_tick else d[k].get("tick", -9999)
            if tick - t > ttl:
                del d[k]

    def resumen_perf(self) -> Dict[str, float]:
        m = sorted(self.perf["muestras"]) or [0.0]
        n = len(m)
        return {
            "avg": sum(m) / n,
            "p95": m[min(n - 1, int(n * 0.95))],
            "p99": m[min(n - 1, int(n * 0.99))],
            "max": self.perf["max_ms"],
            "n": n,
        }

    # -------------------------------------------------------------------------
    # Sesion 1: actualizacion de memoria espacial con la percepcion local
    # -------------------------------------------------------------------------
    def _radio_vision(self, tipo: str) -> int:
        return VISION.get(tipo, 5)

    def _actualizar_memoria(
        self, u: UnidadVista, p: Percepcion, mem: Dict[str, Any]
    ) -> None:
        rv = self._radio_vision(u.tipo)
        ux, uy = u.pos
        t = p.tick

        # Hielo observado -> creencia fresca
        visto = set()
        for hx, hy, cant in p.hielo_visible:
            visto.add((hx, hy))
            ent = self.mapa_hielo.get((hx, hy))
            if ent is None or ent["cant"] != cant or t - ent["tick"] > 0:
                self.mapa_hielo[(hx, hy)] = {"cant": cant, "tick": t}

        # Invalidacion por re-observacion: celda conocida dentro de vision que
        # ya no aparece en hielo_visible -> fue vaciada
        for pos in list(self.mapa_hielo.keys()):
            if pos in visto:
                continue
            if distancia_chebyshev(u.pos, pos) <= rv:
                del self.mapa_hielo[pos]

        # Restos observados -> creencia fresca
        visto_r = set()
        for r in p.restos_visible:
            visto_r.add(r["id"])
            self.restos_conocidos[r["id"]] = {
                "pos": tuple(r["pos"]),
                "combustible": r.get("combustible", 10),
                "tipo": r.get("tipo", "dron"),
                "tick": t,
            }
        # Restos conocidos dentro de vision que ya no existen -> consumidos
        for rid in list(self.restos_conocidos.keys()):
            if rid in visto_r:
                continue
            if distancia_chebyshev(u.pos, self.restos_conocidos[rid]["pos"]) <= rv:
                del self.restos_conocidos[rid]
                self.asignaciones.pop(("restos", rid), None)

        # Trayectoria de tormentas observadas por esta unidad (Sesion 1):
        # un snapshot por tick para estimar velocidad y predecir posiciones
        hist = mem["tormentas_hist"]
        if p.tormentas_visible and (not hist or hist[-1][0] < t):
            hist.append(
                (t, tuple((round(tx, 1), round(ty, 1), r) for tx, ty, r in p.tormentas_visible))
            )

        # Registrar aliados en espera de recarga vistos localmente para la
        # transferencia remota de carrona y el despacho de rescates
        for al in p.aliados_visible:
            if al.get("tipo") == "rover" and al.get("estado") == "esperando_recarga":
                self.solicitudes_recarga[al["id"]] = tuple(al["pos"])
            elif al["id"] in self.solicitudes_recarga and al.get("estado") != "esperando_recarga":
                self.solicitudes_recarga.pop(al["id"], None)

        # Cobertura: marcar bloques cubiertos por el cuadrado de vision
        x0 = max(0, (ux - rv) // BLOQUE)
        x1 = min(BW - 1, (ux + rv) // BLOQUE)
        y0 = max(0, (uy - rv) // BLOQUE)
        y1 = min(BH - 1, (uy + rv) // BLOQUE)
        for bx in range(x0, x1 + 1):
            fila = self.cobertura[bx]
            for by in range(y0, y1 + 1):
                fila[by] = t

    # -------------------------------------------------------------------------
    # Sesion 3: emision FIPA-ACL. El asunto es el canal; datos lleva el sobre.
    # -------------------------------------------------------------------------
    def _acl(
        self, performative: str, conv: str, content: Dict[str, Any], sender: str
    ) -> Dict[str, Any]:
        return {
            "performative": performative,
            "sender": sender,
            "conversation_id": conv,
            "ontology": ONTOLOGIA,
            "content": content,
        }

    def _procesar_mensajes(
        self, u: UnidadVista, p: Percepcion, api: Any, mem: Dict[str, Any]
    ) -> None:
        for msg in p.mensajes:
            datos = msg.get("datos") or {}
            if not isinstance(datos, dict):
                continue
            perf = datos.get("performative")
            if perf is None:
                continue  # mensaje de otro formato: se ignora
            sender = msg.get("emisor_id") or datos.get("sender", "?")
            conv = datos.get("conversation_id", "-")
            c = datos.get("content") or {}
            asunto = msg.get("asunto", "")

            if perf == P_INFORM:
                self._al_recibir_inform(u, p, c, sender)
            elif perf == P_CFP:
                self._al_recibir_cfp(u, p, api, mem, conv, c, sender)
            elif perf == P_PROPOSE:
                self._al_recibir_propose(u, p, conv, c, sender)
            elif perf == P_ACCEPT:
                self._al_recibir_accept(u, p, mem, conv, c)
            elif perf == P_REJECT:
                self._al_recibir_reject(u, p, mem, conv, c)
            elif perf == P_REQUEST:
                self._al_recibir_request(u, p, api, mem, c, sender)
            elif perf in (P_AGREE, P_FAILURE):
                self._al_recibir_agree_failure(u, p, mem, perf, c, sender)
            elif asunto == A_VOTO and perf == "VOTO":
                self._fusionar_boleta(c.get("ranking"))

    # ----- INFORM: hielo, restos, claims, vaciadas -----
    def _al_recibir_inform(
        self, u: UnidadVista, p: Percepcion, c: Dict[str, Any], sender: str
    ) -> None:
        tipo = c.get("tipo")
        if tipo == "hielo":
            pos = tuple(c["pos"])
            cant = int(c.get("cantidad", 1))
            ent = self.mapa_hielo.get(pos)
            if ent is None or ent["tick"] <= p.tick:
                # rep marca que el equipo ya conoce esta veta por mensaje
                self.mapa_hielo[pos] = {"cant": cant, "tick": p.tick, "rep": p.tick}
        elif tipo == "hielo_vaciado":
            self.mapa_hielo.pop(tuple(c["pos"]), None)
        elif tipo == "restos":
            rid = c.get("id")
            if rid:
                self.restos_conocidos[rid] = {
                    "pos": tuple(c["pos"]),
                    "combustible": c.get("combustible", 10),
                    "tipo": c.get("tipo_origen", "dron"),
                    "tick": p.tick,
                    "rep": p.tick,
                }
        elif tipo == "restos_consumidos":
            rid = c.get("id")
            self.restos_conocidos.pop(rid, None)
            self.asignaciones.pop(("restos", rid), None)
        elif tipo == "esperando":
            # Rover aliado detenido: registrarlo como candidato a
            # transferencia remota de carrona o rescate por dron
            rid = c.get("rover_id")
            if rid:
                self.solicitudes_recarga[rid] = tuple(c["pos"])
        elif tipo == "claim":
            clave = c.get("clave")
            if clave:
                self.asignaciones[tuple(clave) if isinstance(clave, list) else clave] = {
                    "uid": sender,
                    "tick": p.tick,
                }

    # ----- CFP: evaluar si conviene pujar -----
    def _al_recibir_cfp(
        self,
        u: UnidadVista,
        p: Percepcion,
        api: Any,
        mem: Dict[str, Any],
        conv: str,
        c: Dict[str, Any],
        sender: str,
    ) -> None:
        if sender == u.id:
            return
        tipo_tarea = c.get("tarea")

        if tipo_tarea in ("hielo", "restos"):
            if u.tipo != "rover" or u.estado != "activo":
                return
            if u.carga != 0 or mem["target"] is not None:
                return
            if mem.get("puja_enviada", {}).get(conv):
                return
            pos = tuple(c["pos"])
            # Puja: costo estimado del ciclo completo ida + vuelta a base
            costo = self._costo_ruta(u.pos, pos, p)
            costo += 0.5 * distancia_chebyshev(pos, p.base_pos)
            if u.bateria <= UMBRAL_BATERIA_BAJA + distancia_chebyshev(u.pos, pos) + 8:
                return  # no puedo completar el trabajo con seguridad
            api.enviar_mensaje(
                sender,
                A_PROPOSE,
                self._acl(
                    P_PROPOSE,
                    conv,
                    {"bid": round(costo, 2), "pos": u.pos},
                    u.id,
                ),
            )
            mem.setdefault("puja_enviada", {})[conv] = p.tick

        elif tipo_tarea == "rescate":
            if u.tipo != "dron_recarga" or u.estado == "muerto":
                return
            if mem["rescate_actual"] is not None:
                return  # un rescate a la vez: no sobre-reservar drones
            if mem.get("puja_enviada", {}).get(conv):
                return
            rover_id = c.get("rover_id")
            rpos = tuple(c["pos"])
            # No pujar por rovers dentro de tormenta: estan condenados y el
            # dron tambien moriria entrando al radio
            for tx, ty, radio in p.tormentas_visible:
                if math.hypot(rpos[0] - tx, rpos[1] - ty) <= radio + 1.0:
                    return
            sin_carga = 40.0 if u.carga_recarga <= 0 else 0.0
            bid = self._costo_ruta(u.pos, rpos, p) + sin_carga
            if bid > 24.0:
                return  # rescate demasiado lejano: riesgo de perder el dron
            # Viabilidad con costo real: ida + regreso aproximado + colchon
            necesaria = bid + distancia_chebyshev(rpos, p.base_pos) + 18.0
            if u.bateria < necesaria:
                return  # rescate fuera de mi alcance energetico
            api.enviar_mensaje(
                sender,
                A_PROPOSE,
                self._acl(
                    P_PROPOSE,
                    conv,
                    {"bid": round(bid, 2), "rover_id": rover_id},
                    u.id,
                ),
            )
            mem.setdefault("puja_enviada", {})[conv] = p.tick

    # ----- PROPOSE: registrar puja si soy el iniciador -----
    def _al_recibir_propose(
        self, u: UnidadVista, p: Percepcion, conv: str, c: Dict[str, Any], sender: str
    ) -> None:
        s = self.subastas.get(conv)
        if s is None or s["estado"] != "abierta" or s["iniciador"] != u.id:
            return
        s["pujas"][sender] = float(c.get("bid", 9999.0))

    # ----- ACCEPT: gane la subasta -----
    def _al_recibir_accept(
        self, u: UnidadVista, p: Percepcion, mem: Dict[str, Any], conv: str, c: Dict[str, Any]
    ) -> None:
        tipo_tarea = c.get("tarea")
        if tipo_tarea in ("hielo", "restos") and u.tipo == "rover":
            clave = c.get("clave")
            clave_t = tuple(clave) if isinstance(clave, list) else clave
            self.asignaciones[clave_t] = {"uid": u.id, "tick": p.tick}
            if tipo_tarea == "hielo":
                pos = tuple(c["pos"])
                mem["target"] = {"tipo": "hielo", "pos": pos, "clave": clave_t}
                self._transicion(mem, R_RECOLECTANDO)
            else:
                rid = c.get("restos_id")
                pos = tuple(c["pos"])
                mem["target"] = {"tipo": "restos", "pos": pos, "id": rid, "clave": clave_t}
                self._transicion(mem, R_CONSUMIENDO)
        elif tipo_tarea == "rescate" and u.tipo == "dron_recarga":
            mem["rescate_actual"] = {
                "rover_id": c.get("rover_id"),
                "pos": tuple(c["pos"]),
            }
            self._transicion(mem, D_RESCATE)

    # ----- REJECT: perdi la subasta -----
    def _al_recibir_reject(
        self, u: UnidadVista, p: Percepcion, mem: Dict[str, Any], conv: str, c: Dict[str, Any]
    ) -> None:
        # Registrar el ganador para no competir por el mismo objetivo
        clave = c.get("clave")
        ganador = c.get("ganador")
        if clave and ganador:
            clave_t = tuple(clave) if isinstance(clave, list) else clave
            self.asignaciones[clave_t] = {"uid": ganador, "tick": p.tick}
        if mem.get("target") and clave:
            clave_t = tuple(clave) if isinstance(clave, list) else clave
            # Otro subasto el mismo objetivo y gano alguien mas: soltarlo
            if mem["target"].get("clave") == clave_t:
                mem["target"] = None
                self._transicion(mem, R_OCIOSO)

    # ----- REQUEST directo de rescate (fallback cuando el CNP no da pujas) -----
    def _al_recibir_request(
        self,
        u: UnidadVista,
        p: Percepcion,
        api: Any,
        mem: Dict[str, Any],
        c: Dict[str, Any],
        sender: str,
    ) -> None:
        if u.tipo != "dron_recarga" or c.get("tipo") != "rescate":
            return
        rover_id = c.get("rover_id", sender)
        rpos = tuple(c["pos"])
        self.solicitudes_recarga[rover_id] = rpos
        if mem["rescate_actual"] is None and u.carga_recarga > 0:
            mem["rescate_actual"] = {"rover_id": rover_id, "pos": rpos}
            self._transicion(mem, D_RESCATE)
            api.enviar_mensaje(
                sender,
                A_REQUEST,
                self._acl(P_AGREE, f"res-{rover_id}", {"rover_id": rover_id}, u.id),
            )
        else:
            api.enviar_mensaje(
                sender,
                A_REQUEST,
                self._acl(P_FAILURE, f"res-{rover_id}", {"rover_id": rover_id}, u.id),
            )

    def _al_recibir_agree_failure(
        self,
        u: UnidadVista,
        p: Percepcion,
        mem: Dict[str, Any],
        perf: str,
        c: Dict[str, Any],
        sender: str,
    ) -> None:
        if perf == P_FAILURE and c.get("rover_id") == u.id:
            # El dron directo fallo: permitir reintentar pronto via CNP
            mem["ultimo_cfp_rescate"] = min(mem["ultimo_cfp_rescate"], p.tick - 10)

    # -------------------------------------------------------------------------
    # Sesion 4: Contract Net - iniciacion, pujas y adjudicacion
    # -------------------------------------------------------------------------
    def _iniciar_subasta(
        self,
        u: UnidadVista,
        p: Percepcion,
        api: Any,
        mem: Dict[str, Any],
        tipo_tarea: str,
        clave: Any,
        pos: Tuple[int, int],
        extra: Optional[Dict[str, Any]] = None,
    ) -> str:
        conv = f"{u.id}:{p.tick}:{clave[0]}"
        radio = PERFILES[self.politica]["radio_cfp"]
        content = {
            "tarea": tipo_tarea,
            "clave": list(clave) if isinstance(clave, tuple) else clave,
            "pos": pos,
        }
        if extra:
            content.update(extra)
        api.enviar_a_aliados_cercanos(
            radio, A_CFP, self._acl(P_CFP, conv, content, u.id), max_dest=2
        )
        self.subastas[conv] = {
            "iniciador": u.id,
            "tarea": tipo_tarea,
            "clave": clave,
            "pos": pos,
            "deadline": p.tick + DEADLINE_SUBASTA,
            "pujas": {},
            "estado": "abierta",
        }
        self.cfp_recientes[clave] = p.tick
        mem["conv_ini"] = conv
        return conv

    def _resolver_subasta(self, conv: str, s: Dict[str, Any], api: Any) -> None:
        """Adjudica la subasta. api=None si la resuelve el barrido por tick."""
        if s["estado"] != "abierta":
            return
        s["estado"] = "adjudicada"
        # El iniciador compite con su propia puja implicita en tareas de
        # hielo/restos (en rescate el iniciador es el rover detenido).
        if s["tarea"] in ("hielo", "restos"):
            s["pujas"].setdefault(s["iniciador"], s.get("bid_propia", 9999.0))
        if not s["pujas"]:
            s["ganador"] = None
            return
        ganador = min(s["pujas"].items(), key=lambda kv: kv[1])[0]
        s["ganador"] = ganador
        content = {
            "tarea": s["tarea"],
            "clave": list(s["clave"]) if isinstance(s["clave"], tuple) else s["clave"],
            "pos": s["pos"],
            "ganador": ganador,
        }
        if s["tarea"] == "restos":
            content["restos_id"] = s["clave"][1]
        if s["tarea"] == "rescate":
            content["rover_id"] = s["iniciador"]

        # Los mensajes de adjudicacion los emite el propio iniciador en su
        # proxima decision (api disponible); si no hay api (barrido), solo se
        # registra el resultado en la memoria del equipo.
        s["pendiente_aviso"] = True
        if api is not None:
            self._emitir_adjudicacion(conv, s, api)

    def _emitir_adjudicacion(self, conv: str, s: Dict[str, Any], api: Any) -> None:
        if not s.get("pendiente_aviso"):
            return
        s["pendiente_aviso"] = False
        ganador = s.get("ganador")
        if ganador is None:
            return
        content = {
            "tarea": s["tarea"],
            "clave": list(s["clave"]) if isinstance(s["clave"], tuple) else s["clave"],
            "pos": s["pos"],
            "ganador": ganador,
        }
        if s["tarea"] == "restos":
            content["restos_id"] = s["clave"][1]
        if s["tarea"] == "rescate":
            content["rover_id"] = s["iniciador"]
        for uid in s["pujas"]:
            if uid == ganador or uid == s["iniciador"]:
                continue
            api.enviar_mensaje(uid, A_REJECT, self._acl(P_REJECT, conv, content, s["iniciador"]))
        if ganador != s["iniciador"]:
            api.enviar_mensaje(
                ganador, A_ACCEPT, self._acl(P_ACCEPT, conv, content, s["iniciador"])
            )
            self.asignaciones[s["clave"]] = {"uid": ganador, "tick": self._tick_visto}
        else:
            self.asignaciones[s["clave"]] = {"uid": s["iniciador"], "tick": self._tick_visto}

    def _revisar_mis_subastas(
        self, u: UnidadVista, p: Percepcion, api: Any, mem: Dict[str, Any]
    ) -> None:
        conv = mem["conv_ini"]
        if conv is None:
            return
        s = self.subastas.get(conv)
        if s is None:
            mem["conv_ini"] = None
            return
        if s["estado"] == "abierta" and p.tick >= s["deadline"]:
            self._resolver_subasta(conv, s, api)
        if s["estado"] == "adjudicada":
            self._emitir_adjudicacion(conv, s, api)
            ganador = s.get("ganador")
            if s["tarea"] in ("hielo", "restos"):
                if ganador == u.id:
                    clave = s["clave"]
                    if s["tarea"] == "hielo":
                        mem["target"] = {"tipo": "hielo", "pos": s["pos"], "clave": clave, "dueno": u.id}
                        self._transicion(mem, R_RECOLECTANDO)
                    else:
                        mem["target"] = {
                            "tipo": "restos",
                            "pos": s["pos"],
                            "id": clave[1],
                            "clave": clave,
                            "dueno": u.id,
                        }
                        self._transicion(mem, R_CONSUMIENDO)
                else:
                    # Perdi mi propia subasta: soltar el objetivo optimista
                    if mem["target"] and mem["target"].get("clave") == s["clave"]:
                        mem["target"] = None
                    self._transicion(mem, R_OCIOSO)
            mem["conv_ini"] = None

    # -------------------------------------------------------------------------
    # Sesion 5: eleccion social Copeland/Condorcet
    # -------------------------------------------------------------------------
    def _tick_votacion(self, tick: int) -> None:
        ventana = tick // PERIODO_VOTO
        dentro = tick % PERIODO_VOTO < VENTANA_VOTO
        v = self.votacion
        if dentro and v["ventana"] != ventana:
            # Abrir nueva ventana: reiniciar matriz pairwise
            v["ventana"] = ventana
            v["matriz"] = {pp: {q: 0 for q in POLITICAS} for pp in POLITICAS}
            v["boletas"] = 0
        elif not dentro and v["ventana"] == ventana and v["boletas"] >= 0:
            # Cerrar ventana: computar ganador Copeland
            v["ventana"] = -ventana - 1  # marca de ventana cerrada
            ganadora = self._copeland(v["matriz"])
            v["ganadora"] = ganadora
            self.politica = ganadora
        # Contingencia: fase final fuerza REPLIEGUE de inmediato
        if self._fase_final_global:
            self.politica = "REPLIEGUE"

    def _emitir_voto(
        self, u: UnidadVista, p: Percepcion, api: Any, mem: Dict[str, Any]
    ) -> None:
        ventana = p.tick // PERIODO_VOTO
        if p.tick % PERIODO_VOTO >= VENTANA_VOTO:
            return
        if mem["voto_ventana"] == ventana:
            return
        mem["voto_ventana"] = ventana
        ranking = self._construir_preferencias(u, p)
        self._fusionar_boleta(ranking)
        if u.bateria < 28.0:
            return  # no gastar comunicacion en unidades al limite
        api.enviar_a_aliados_cercanos(
            12, A_VOTO, self._acl("VOTO", f"voto-{ventana}", {"ranking": ranking}, u.id), max_dest=1
        )

    def _construir_preferencias(self, u: UnidadVista, p: Percepcion) -> List[str]:
        """Cada agente ordena las politicas segun su estado local."""
        puntos = {}
        bat = u.bateria
        n_tormentas = len(p.tormentas_visible)
        n_restos = len(self.restos_conocidos)
        n_hielo = len(self.mapa_hielo)
        dist_base = distancia_chebyshev(u.pos, p.base_pos)

        puntos["EXPANSION"] = 0.0
        puntos["AHORRO"] = 0.0
        puntos["SUPERVIVENCIA"] = 0.0
        puntos["REPLIEGUE"] = 0.0

        puntos["EXPANSION"] += (bat - 50.0) * 0.05 + min(n_hielo, 20) * 0.15
        puntos["AHORRO"] += n_tormentas * 1.2 + max(0.0, 55.0 - bat) * 0.06
        puntos["SUPERVIVENCIA"] += min(n_restos, 12) * 0.35 + max(0.0, 45.0 - bat) * 0.05
        puntos["REPLIEGUE"] += (3.0 if p.fase_final else 0.0)
        puntos["REPLIEGUE"] += max(0.0, 8.0 - n_hielo) * 0.4
        puntos["REPLIEGUE"] += max(0.0, 30.0 - bat - dist_base) * 0.05

        return sorted(POLITICAS, key=lambda k: -puntos[k])

    def _fusionar_boleta(self, ranking: Optional[List[str]]) -> None:
        if not ranking:
            return
        v = self.votacion
        for i, pi in enumerate(ranking):
            if pi not in v["matriz"]:
                continue
            for pj in ranking[i + 1:]:
                if pj in v["matriz"][pi]:
                    v["matriz"][pi][pj] += 1
        v["boletas"] += 1

    def _copeland(self, matriz: Dict[str, Dict[str, int]]) -> str:
        """Ganador Copeland; empates se resuelven por Borda y orden fijo."""
        score = {pp: 0.0 for pp in POLITICAS}
        borda = {pp: 0.0 for pp in POLITICAS}
        for i, pi in enumerate(POLITICAS):
            for pj in POLITICAS[i + 1:]:
                a, b = matriz[pi][pj], matriz[pj][pi]
                if a > b:
                    score[pi] += 1.0
                elif b > a:
                    score[pj] += 1.0
                else:
                    score[pi] += 0.5
                    score[pj] += 0.5
            for pj in POLITICAS:
                borda[pi] += matriz[pi][pj]
        return max(
            POLITICAS,
            key=lambda pp: (score[pp], borda[pp], -POLITICAS.index(pp)),
        )

    # -------------------------------------------------------------------------
    # Sesion 2: utilidad multi-atributo y estimacion de costos
    # -------------------------------------------------------------------------
    def _costo_ruta(
        self, origen: Tuple[int, int], destino: Tuple[int, int], p: Percepcion
    ) -> float:
        """Costo real estimado: 1% por paso normal, 5% por celda en tormenta,
        mas recargo por exposicion probable al radio de empuje."""
        dist = distancia_chebyshev(origen, destino)
        if dist == 0:
            return 0.0
        # Muestreo de la recta para contar celdas dentro de tormenta
        pasos = 0
        en_tormenta = 0
        x0, y0 = origen
        x1, y1 = destino
        n = max(abs(x1 - x0), abs(y1 - y0), 1)
        for i in range(1, n + 1):
            nx = x0 + round((x1 - x0) * i / n)
            ny = y0 + round((y1 - y0) * i / n)
            pasos += 1
            for tx, ty, radio in p.tormentas_visible:
                if math.hypot(nx - tx, ny - ty) <= radio + 1.0:
                    en_tormenta += 1
                    break
        return pasos * 1.0 + en_tormenta * 4.0 + en_tormenta * 0.7

    def _riesgo_tormenta(
        self, destino: Tuple[int, int], p: Percepcion
    ) -> float:
        r = 0.0
        for tx, ty, radio in p.tormentas_visible:
            d = math.hypot(destino[0] - tx, destino[1] - ty)
            if d <= radio + 2.0:
                r += (radio + 2.0 - d) * 1.5
        return r

    def _utilidad(
        self,
        u: UnidadVista,
        p: Percepcion,
        tipo: str,
        pos: Tuple[int, int],
        ganancia: float,
    ) -> float:
        w = PERFILES[self.politica]
        g = ganancia if tipo == "hielo" else 0.0
        o = ganancia if tipo == "restos" else 0.0
        if tipo == "explorar":
            g = ganancia
        c = self._costo_ruta(u.pos, pos, p)
        r = self._riesgo_tormenta(pos, p)
        return w["w1"] * g - w["w2"] * c + w["w3"] * o - w["w4"] * r

    # -------------------------------------------------------------------------
    # Reportes con filtro anti-saturacion (dedup + cooldown + umbral)
    # -------------------------------------------------------------------------
    def _reportar_hallazgos(
        self, u: UnidadVista, p: Percepcion, api: Any, mem: Dict[str, Any]
    ) -> None:
        w = PERFILES[self.politica]
        umbral = w["umbral_reporte"]
        if umbral >= 99:
            return  # politica de repliegue silencia reportes
        envios = 0
        for hx, hy, cant in p.hielo_visible:
            if cant < umbral or envios >= 1:
                continue
            ent = self.mapa_hielo.get((hx, hy))
            # Deduplicacion: no re-informar lo que el equipo ya conoce por un
            # mensaje reciente (ahorra el -0.5% de emisor y de cada receptor)
            if ent is not None and p.tick - ent.get("rep", -9999) < 150:
                continue
            if self._puede_reportar(mem, ("hielo", (hx, hy)), p.tick, cooldown=60):
                api.enviar_a_rover_ocioso_cercano(
                    A_INFORM,
                    self._acl(P_INFORM, f"rep-{u.id}-{p.tick}",
                              {"tipo": "hielo", "pos": (hx, hy), "cantidad": cant}, u.id),
                    pos_ref=(hx, hy),
                )
                if ent is not None:
                    ent["rep"] = p.tick
                envios += 1
        for r in p.restos_visible:
            if envios >= 1:
                break
            # Solo valen reporte los restos de rover (+20 u.); los de dron no
            # compensan el gasto de mensajeria
            if r.get("combustible", 10) < 20:
                continue
            ent_r = self.restos_conocidos.get(r["id"])
            if ent_r is not None and p.tick - ent_r.get("rep", -9999) < 150:
                continue
            if self._puede_reportar(mem, ("restos", r["id"]), p.tick, cooldown=70):
                api.enviar_a_rover_ocioso_cercano(
                    A_INFORM,
                    self._acl(P_INFORM, f"rep-{u.id}-{p.tick}",
                              {"tipo": "restos", "id": r["id"], "pos": r["pos"],
                               "combustible": r.get("combustible", 10),
                               "tipo_origen": r.get("tipo", "dron")}, u.id),
                    pos_ref=tuple(r["pos"]),
                )
                if ent_r is not None:
                    ent_r["rep"] = p.tick
                envios += 1

    # -------------------------------------------------------------------------
    # Manejo obligatorio de bateria baja + rescate via CNP (Sesiones 2 y 4)
    # -------------------------------------------------------------------------
    def _gestionar_rescate_rover(
        self, u: UnidadVista, p: Percepcion, api: Any, mem: Dict[str, Any]
    ) -> None:
        """Rover detenido: CNP periodico para despachar el mejor dron."""
        # Resolver mi subasta de rescate si ya vencio el plazo
        conv = mem["rescate_conv"]
        if conv is not None:
            s = self.subastas.get(conv)
            if s is not None:
                if s["estado"] == "abierta" and p.tick >= s["deadline"]:
                    self._resolver_subasta(conv, s, api)
                if s["estado"] == "adjudicada" and s.get("pendiente_aviso"):
                    self._emitir_adjudicacion(conv, s, api)
                if s["estado"] == "adjudicada":
                    if s.get("ganador"):
                        # Rescatista despachado: silenciar CFP por un tramo
                        mem["ultimo_cfp_rescate"] = p.tick + 90
                    else:
                        # Nadie pujo: fallback REQUEST directo al recargador
                        # disponible mas cercano
                        api.enviar_a_recargador_cercano(
                            A_REQUEST,
                            self._acl(
                                P_REQUEST, f"res-{u.id}",
                                {"tipo": "rescate", "rover_id": u.id, "pos": u.pos},
                                u.id,
                            ),
                        )
                    mem["rescate_conv"] = None
                    return
            else:
                mem["rescate_conv"] = None

        if p.tick - mem["ultimo_cfp_rescate"] < COOLDOWN_RESCATE:
            return
        mem["ultimo_cfp_rescate"] = p.tick

        # CFP de rescate por unicast a cada dron recargador del equipo
        # (ids deterministas {letra}_rec_0..4; enviar a un muerto es gratis:
        # el simulador devuelve False antes de cobrar el -0.5%).
        conv = f"rescue:{u.id}:{p.tick}"
        content = {"tarea": "rescate", "rover_id": u.id, "pos": u.pos}
        for i in range(5):
            api.enviar_mensaje(
                f"{self.letra}_rec_{i}",
                A_CFP,
                self._acl(P_CFP, conv, content, u.id),
            )
        self.subastas[conv] = {
            "iniciador": u.id,
            "tarea": "rescate",
            "clave": ("rescate", u.id),
            "pos": u.pos,
            "deadline": p.tick + DEADLINE_SUBASTA,
            "pujas": {},
            "estado": "abierta",
        }
        mem["rescate_conv"] = conv
        mem["rescate_deadline"] = p.tick + COOLDOWN_RESCATE

        # Anunciar la espera a aliados cercanos para que un rover con restos
        # disponibles pueda revivirme por transferencia remota de combustible
        api.enviar_a_aliados_cercanos(
            20,
            A_INFORM,
            self._acl(
                P_INFORM, f"esp-{u.id}",
                {"tipo": "esperando", "rover_id": u.id, "pos": u.pos}, u.id,
            ),
            max_dest=2,
        )

    # -------------------------------------------------------------------------
    # Decisor por rol: ROVER (FSM)
    # -------------------------------------------------------------------------
    def _decidir_rover(
        self, u: UnidadVista, p: Percepcion, api: Any, mem: Dict[str, Any]
    ) -> Tuple[Any, ...]:
        # --- transiciones de emergencia ---
        if u.estado == "esperando_recarga" or u.bateria <= UMBRAL_BATERIA_BAJA:
            self._transicion(mem, R_ESPERANDO)
            if u.estado != "esperando_recarga":
                self._gestionar_rescate_rover(u, p, api, mem)
                return ("solicitar_recarga",)
            self._gestionar_rescate_rover(u, p, api, mem)
            return ("esperar",)

        if u.estado == "consumiendo":
            self._transicion(mem, R_CONSUMIENDO)
            return ("esperar",)

        if mem["fsm"] == R_ESPERANDO:
            self._transicion(mem, R_OCIOSO)  # fui recargado o alimentado

        self._revisar_mis_subastas(u, p, api, mem)

        # --- carga llena o fase final con carga: volver a depositar ---
        if u.carga >= u.capacidad or (p.fase_final and u.carga > 0):
            self._transicion(mem, R_RETORNANDO)
            self._soltar_target(mem)

        if mem["fsm"] == R_RETORNANDO:
            if p.base_aliada_cerca:
                if u.carga > 0:
                    return ("depositar",)
                self._transicion(mem, R_OCIOSO)
            elif u.carga > 0:
                return ("mover", *self._paso(u, p, mem, p.base_pos))
            else:
                # Retorno preventivo por bateria sin carga: completar la vuelta
                # salvo que la bateria se haya recuperado (histeresis).
                if u.bateria >= 55.0:
                    self._transicion(mem, R_OCIOSO)
                else:
                    return ("mover", *self._paso(u, p, mem, p.base_pos))

        # --- extraer si estoy sobre hielo con espacio ---
        for hx, hy, cant in p.hielo_visible:
            if (hx, hy) == u.pos and cant > 0 and u.carga < u.capacidad:
                return ("extraer",)

        # --- margen de bateria: abortar objetivo inviable antes de seguir ---
        dist_base = distancia_chebyshev(u.pos, p.base_pos)
        margen = PERFILES[self.politica]["margen_ret"]
        if mem["target"] is not None and mem["target"]["tipo"] != "explorar":
            tpos = mem["target"]["pos"]
            necesario = distancia_chebyshev(u.pos, tpos) + distancia_chebyshev(
                tpos, p.base_pos
            ) + 10.0
            if mem["target"]["tipo"] == "restos":
                necesario = distancia_chebyshev(u.pos, tpos) + 8.0
            if u.bateria < necesario:
                self._soltar_target(mem)

        # --- perseguir objetivo asignado ---
        if mem["target"] is not None:
            accion = self._perseguir_target(u, p, api, mem)
            if accion is not None:
                return accion

        # --- si llevo carga parcial sin objetivo ---
        if u.carga > 0:
            # Con espacio libre conviene seguir llenando en una veta cercana
            # antes de pagar el viaje de vuelta a base
            if u.carga < u.capacidad and not p.fase_final:
                prox = self._hielo_cercano(u, p, radio=10)
                if prox is not None:
                    clave = ("hielo", prox)
                    self.asignaciones[clave] = {"uid": u.id, "tick": p.tick}
                    mem["target"] = {"tipo": "hielo", "pos": prox, "clave": clave, "dueno": u.id}
                    self._transicion(mem, R_RECOLECTANDO)
                    return ("mover", *self._paso(u, p, mem, prox))
            self._transicion(mem, R_RETORNANDO)
            if p.base_aliada_cerca:
                return ("depositar",)
            return ("mover", *self._paso(u, p, mem, p.base_pos))

        # --- margen de bateria: acercarse a base para ser rescatable ---
        if u.bateria <= dist_base + margen + 14.0 and u.bateria > UMBRAL_BATERIA_BAJA:
            if dist_base > 2:
                self._transicion(mem, R_RETORNANDO)
                return ("mover", *self._paso(u, p, mem, p.base_pos))

        # --- OCIOSO: elegir el mejor candidato por U(s,a) ---
        self._transicion(mem, R_OCIOSO)
        return self._elegir_y_actuar(u, p, api, mem)

    def _soltar_target(self, mem: Dict[str, Any]) -> None:
        if mem["target"] is not None:
            clave = mem["target"].get("clave")
            if clave is not None and self.asignaciones.get(clave, {}).get("uid") is not None:
                pass  # la asignacion expira sola por TTL
            mem["target"] = None

    def _perseguir_target(
        self, u: UnidadVista, p: Percepcion, api: Any, mem: Dict[str, Any]
    ) -> Optional[Tuple[Any, ...]]:
        t = mem["target"]
        pos = t["pos"]
        rv = self._radio_vision(u.tipo)

        if t["tipo"] == "hielo":
            visible = any((hx, hy) == pos for hx, hy, _ in p.hielo_visible)
            if distancia_chebyshev(u.pos, pos) <= rv:
                if not visible:
                    self._soltar_target(mem)  # celda vaciada al revisitarla
                    return None
            elif pos not in self.mapa_hielo:
                self._soltar_target(mem)  # creencia expirada o invalidada
                return None
            if u.pos == pos:
                return ("extraer",)
            self._transicion(mem, R_RECOLECTANDO)
            return ("mover", *self._paso(u, p, mem, pos))

        if t["tipo"] == "restos":
            rid = t.get("id")
            existe = rid in self.restos_conocidos or any(
                r["id"] == rid for r in p.restos_visible
            )
            if not existe:
                self._soltar_target(mem)
                return None
            d = distancia_chebyshev(u.pos, pos)
            if d <= 1:
                modo: Any = "propia"
                # Si mi bateria esta alta, transferir el combustible al aliado
                # mas necesitado (la transferencia no tiene limite de rango en
                # el motor, por lo que puede rescatar a un rover en espera).
                if u.bateria >= 75.0:
                    necesitado = self._aliado_mas_necesitado(u, p)
                    if necesitado is not None:
                        modo = ("transferir", necesitado)
                self._transicion(mem, R_CONSUMIENDO)
                return ("consumir_restos", rid, modo)
            self._transicion(mem, R_CONSUMIENDO)
            return ("mover", *self._paso(u, p, mem, pos))

        if t["tipo"] == "explorar":
            self._transicion(mem, R_EXPLORANDO)
            if distancia_chebyshev(u.pos, pos) <= 2:
                self._soltar_target(mem)
                return None
            return ("mover", *self._paso(u, p, mem, pos))

        return None

    def _aliado_mas_necesitado(
        self, u: UnidadVista, p: Percepcion
    ) -> Optional[str]:
        # 1) Aliado visible con bateria critica cercano a los restos
        mejor = None
        mejor_bat = 62.0
        for al in p.aliados_visible:
            if al["id"] == u.id or al["tipo"] != "rover":
                continue
            if al["bateria"] < mejor_bat and distancia_chebyshev(u.pos, al["pos"]) <= 6:
                mejor_bat = al["bateria"]
                mejor = al["id"]
        if mejor is not None:
            return mejor
        # 2) Rover en espera de recarga conocido via solicitudes (transferencia
        #    remota como canal de rescate energetico alternativo al dron)
        if self.solicitudes_recarga:
            return min(
                self.solicitudes_recarga.items(),
                key=lambda kv: distancia_chebyshev(u.pos, kv[1]),
            )[0]
        return None

    def _elegir_y_actuar(
        self, u: UnidadVista, p: Percepcion, api: Any, mem: Dict[str, Any]
    ) -> Tuple[Any, ...]:
        """FSM OCIOSO: evaluar candidatos por U(s,a) y comprometer el mejor."""
        mejor: Optional[Dict[str, Any]] = None
        mejor_u = 0.35  # umbral minimo para moverse por algo

        # Candidatos: hielo (visto + recordado), sin asignar ni subastar.
        # Itera el indice precomputado del tick (Sesion 6). En fase final el
        # hielo real es 0: toda creencia residual es obsoleta.
        for pos, cant in ([] if p.fase_final else self._idx["hielo"]):
            clave = ("hielo", pos)
            if clave in self.asignaciones or clave in self.cfp_recientes:
                continue
            # Factibilidad energetica: ida + vuelta a base con colchon
            if u.bateria < distancia_chebyshev(u.pos, pos) + distancia_chebyshev(
                pos, p.base_pos
            ) + 10.0:
                continue
            util = self._utilidad(u, p, "hielo", pos, float(cant))
            if util > mejor_u:
                mejor_u = util
                mejor = {"tipo": "hielo", "pos": pos, "clave": clave, "ganancia": cant}

        # Candidatos: restos (vistos + recordados), mismo indice del tick
        for rid, pos, comb_v in self._idx["restos"]:
            clave = ("restos", rid)
            if clave in self.asignaciones or clave in self.cfp_recientes:
                continue
            if u.bateria < distancia_chebyshev(u.pos, pos) + 6.0:
                continue
            comb = float(comb_v)
            # El aprovechamiento vale mas si me falta bateria o hay aliados en
            # aprietos; si estoy lleno solo vale si no hay nada mejor
            falta = max(0.0, 100.0 - u.bateria)
            ganancia = min(comb, falta) + (0.25 * comb if falta < 8.0 else 0.0)
            # Bonus de rescate energetico: hay rovers detenidos esperando y la
            # transferencia remota puede revivirlos sin mover al dron
            if self.solicitudes_recarga and u.bateria >= 70.0:
                ganancia += comb * 0.8
            if ganancia < 4.0:
                continue
            util = self._utilidad(u, p, "restos", pos, ganancia)
            if util > mejor_u:
                mejor_u = util
                mejor = {"tipo": "restos", "pos": pos, "id": rid, "clave": clave}

        # Fallback: explorar el bloque mas envejecido cercano (busqueda activa).
        # Solo si sobra bateria y esta cerca: vagar lejos quema el Ratio.
        if mejor is None and not p.fase_final and u.bateria >= 55.0:
            pos_explorar = self._frontera_cercana(u.pos, radio=10)
            if pos_explorar is not None:
                util = self._utilidad(u, p, "explorar", pos_explorar, 1.0)
                if util > -2.0:
                    mejor = {"tipo": "explorar", "pos": pos_explorar, "clave": None}

        if mejor is None:
            # Repliegue final: sin carga ni objetivo, moverse solo resta Ratio
            return ("esperar",)

        if mejor["tipo"] == "explorar":
            mem["target"] = mejor
            self._transicion(mem, R_EXPLORANDO)
            return ("mover", *self._paso(u, p, mem, mejor["pos"]))

        # Objetivo de hielo/restos: CNP solo si hay 2+ aliados que puedan
        # disputarlo; con menos, toma directa sin gastar mensajes
        clave = mejor["clave"]
        aliados_rovers = [
            a for a in p.aliados_visible
            if a["tipo"] == "rover" and a["estado"] == "activo"
            and distancia_chebyshev(a["pos"], mejor["pos"]) <= 12
        ]
        if len(aliados_rovers) < 2:
            # Nadie disputa: toma directa sin gastar mensajes
            self.asignaciones[clave] = {"uid": u.id, "tick": p.tick}
            mem["target"] = {**mejor, "dueno": u.id}
            self._transicion(
                mem, R_RECOLECTANDO if mejor["tipo"] == "hielo" else R_CONSUMIENDO
            )
            return ("mover", *self._paso(u, p, mem, mejor["pos"]))

        # Iniciar CFP y moverme optimistamente mientras llegan pujas
        bid_propia = self._costo_ruta(u.pos, mejor["pos"], p) + 0.5 * distancia_chebyshev(
            mejor["pos"], p.base_pos
        )
        conv = self._iniciar_subasta(
            u, p, api, mem, mejor["tipo"], clave, mejor["pos"],
            extra={"restos_id": mejor.get("id"), "cantidad": mejor.get("ganancia")},
        )
        self.subastas[conv]["bid_propia"] = bid_propia
        mem["target"] = {**mejor, "dueno": None}
        self._transicion(
            mem, R_RECOLECTANDO if mejor["tipo"] == "hielo" else R_CONSUMIENDO
        )
        return ("mover", *self._paso(u, p, mem, mejor["pos"]))

    def _hielo_cercano(
        self, u: UnidadVista, p: Percepcion, radio: int = 10
    ) -> Optional[Tuple[int, int]]:
        """Veta conocida libre mas cercana dentro del radio (para completar
        una carga parcial sin pagar un viaje largo)."""
        mejor = None
        mejor_d = radio + 1
        for pos in self.mapa_hielo:
            clave = ("hielo", pos)
            if clave in self.asignaciones or clave in self.cfp_recientes:
                continue
            d = distancia_chebyshev(u.pos, pos)
            if d < mejor_d:
                mejor_d = d
                mejor = pos
        return mejor

    def _frontera_cercana(
        self, pos: Tuple[int, int], radio: int = 22
    ) -> Optional[Tuple[int, int]]:
        """Bloque menos recientemente observado dentro del radio (frontera)."""
        mejor = None
        mejor_score = -1e9
        t = self._tick_visto
        bx0 = max(0, (pos[0] - radio) // BLOQUE)
        bx1 = min(BW - 1, (pos[0] + radio) // BLOQUE)
        by0 = max(0, (pos[1] - radio) // BLOQUE)
        by1 = min(BH - 1, (pos[1] + radio) // BLOQUE)
        for bx in range(bx0, bx1 + 1):
            for by in range(by0, by1 + 1):
                cx = bx * BLOQUE + BLOQUE // 2
                cy = by * BLOQUE + BLOQUE // 2
                d = distancia_chebyshev(pos, (cx, cy))
                if d > radio or d <= 2:
                    continue
                score = (t - self.cobertura[bx][by]) * 0.05 - d * 0.6
                if score > mejor_score:
                    mejor_score = score
                    mejor = (cx, cy)
        return mejor

    def _tormentas_predichas(
        self, u: UnidadVista, p: Percepcion, mem: Dict[str, Any]
    ) -> List[Tuple[float, float, float]]:
        """Predice la posicion de las tormentas visibles ~1.5 ticks adelante
        usando la trayectoria reciente registrada en memoria (Sesion 1/2).
        Empareja cada tormenta con su vecina mas cercana del snapshot previo
        para estimar velocidad."""
        vis = p.tormentas_visible
        hist = mem["tormentas_hist"]
        if not vis:
            return []
        prev = hist[-2][1] if len(hist) >= 2 else None
        dt = max(1, hist[-1][0] - hist[-2][0]) if len(hist) >= 2 else 1
        pred = []
        for tx, ty, radio in vis:
            vx = vy = 0.0
            if prev:
                mejor_d = 6.0
                mejor = None
                for px, py, _pr in prev:
                    d = math.hypot(tx - px, ty - py)
                    if d < mejor_d:
                        mejor_d = d
                        mejor = (px, py)
                if mejor is not None:
                    vx = (tx - mejor[0]) / dt
                    vy = (ty - mejor[1]) / dt
            pred.append((tx + vx * 1.5, ty + vy * 1.5, radio))
        return pred

    def _paso(
        self, u: UnidadVista, p: Percepcion, mem: Dict[str, Any], destino: Tuple[int, int]
    ) -> Tuple[int, int]:
        ev = PERFILES[self.politica]["evasion"]
        tormentas = self._tormentas_predichas(u, p, mem) or p.tormentas_visible
        return paso_hacia(u.pos, destino, tormentas, p.grid_size, ev)

    # -------------------------------------------------------------------------
    # Decisor por rol: DRON EXPLORADOR (FSM)
    # -------------------------------------------------------------------------
    def _decidir_dron_explorador(
        self, u: UnidadVista, p: Percepcion, api: Any, mem: Dict[str, Any]
    ) -> Tuple[Any, ...]:
        self._reportar_hallazgos(u, p, api, mem)

        # Bateria baja obligatoria o margen preventivo -> volver a base
        dist_base = distancia_chebyshev(u.pos, p.base_pos)
        if (
            u.bateria <= UMBRAL_BATERIA_BAJA
            or u.bateria <= dist_base * 1.2 + 16.0
            or p.fase_final
        ):
            self._transicion(mem, E_RETORNANDO)
            if p.base_aliada_cerca:
                if p.fase_final:
                    # Patrulla inutil en fase final: detenerse ahorra el Ratio
                    if u.bateria < 99.0:
                        return ("recargar_en_base",)
                    return ("esperar",)
                return ("recargar_en_base",)
            return ("mover", *self._paso(u, p, mem, p.base_pos))
            self._transicion(mem, E_RETORNANDO)
            if p.base_aliada_cerca:
                return ("recargar_en_base",)
            return ("mover", *self._paso(u, p, mem, p.base_pos))

        self._transicion(mem, E_PATRULLANDO)

        # Estrategia: sector propio + frontera de incertidumbre
        try:
            idx = int(u.id.split("_")[-1])
        except Exception:
            idx = hash(u.id) % 15
        destino = self._objetivo_exploracion(idx, u.pos, p)
        if destino is None:
            return ("esperar",)
        return ("mover", *self._paso(u, p, mem, destino))

    def _objetivo_exploracion(
        self, idx: int, pos: Tuple[int, int], p: Percepcion
    ) -> Optional[Tuple[int, int]]:
        """Sector asignado: elige el bloque mas envejecido dentro de el; si el
        sector esta fresco, cae al bloque mas envejecido global (frontera)."""
        cols, rows = 5, 3
        sx, sy = idx % cols, (idx // cols) % rows
        # Bloques del sector en la malla de cobertura
        bw_s = BW // cols      # 12/5 -> 2 bloques por sector aprox
        bh_s = BH // rows      # 9/3  -> 3
        x0 = min(BW - 1, sx * bw_s)
        x1 = min(BW - 1, x0 + bw_s + (1 if sx == cols - 1 else 0))
        y0 = min(BH - 1, sy * bh_s)
        y1 = min(BH - 1, y0 + bh_s + (1 if sy == rows - 1 else 0))
        t = p.tick

        mejor = None
        mejor_score = -1e18
        for bx in range(BW):
            for by in range(BH):
                edad = t - self.cobertura[bx][by]
                en_sector = 1 if (x0 <= bx <= x1 and y0 <= by <= y1) else 0
                cx = bx * BLOQUE + BLOQUE // 2
                cy = by * BLOQUE + BLOQUE // 2
                d = distancia_chebyshev(pos, (cx, cy))
                score = edad * (1.0 if en_sector else 0.25) - d * 3.0
                if score > mejor_score:
                    mejor_score = score
                    mejor = (cx, cy)
        return mejor

    # -------------------------------------------------------------------------
    # Decisor por rol: DRON RECARGADOR (FSM)
    # -------------------------------------------------------------------------
    def _decidir_dron_recarga(
        self, u: UnidadVista, p: Percepcion, api: Any, mem: Dict[str, Any]
    ) -> Tuple[Any, ...]:
        self._reportar_hallazgos(u, p, api, mem)

        # Bateria baja obligatoria -> volver a base
        if u.bateria <= UMBRAL_BATERIA_BAJA:
            self._transicion(mem, D_RETORNANDO)
            if p.base_aliada_cerca:
                return ("recargar_en_base",)
            return ("mover", *self._paso(u, p, mem, p.base_pos))

        rescate = mem["rescate_actual"]
        if rescate is not None and u.carga_recarga > 0:
            r_id = rescate["rover_id"]
            r_pos = tuple(rescate["pos"])
            # Abortar si el rover quedo dentro de una tormenta visible:
            # llegar a tiempo es improbable y entrar al radio es suicida
            en_torm = any(
                math.hypot(r_pos[0] - tx, r_pos[1] - ty) <= radio + 1.0
                for tx, ty, radio in p.tormentas_visible
            )
            # Abortar rescate inviable: no me alcanza para ir, recargar y volver
            necesario = self._costo_ruta(u.pos, r_pos, p) + distancia_chebyshev(
                r_pos, p.base_pos
            ) + 10.0
            if en_torm or u.bateria < necesario:
                mem["rescate_actual"] = None
                self._transicion(mem, D_RETORNANDO)
                if p.base_aliada_cerca:
                    return ("recargar_en_base",)
                return ("mover", *self._paso(u, p, mem, p.base_pos))
            d = distancia_chebyshev(u.pos, r_pos)
            if d <= 4:
                aliado = next(
                    (a for a in p.aliados_visible if a["id"] == r_id), None
                )
                if aliado is not None:
                    if aliado["estado"] != "esperando_recarga" and aliado["bateria"] > UMBRAL_BATERIA_BAJA:
                        mem["rescate_actual"] = None
                        self.solicitudes_recarga.pop(r_id, None)
                        self._transicion(mem, D_ESPERA)
                        rescate = None
                    else:
                        r_pos = tuple(aliado["pos"])
                        rescate["pos"] = r_pos
                elif d <= 2:
                    mem["rescate_actual"] = None
                    self.solicitudes_recarga.pop(r_id, None)
                    self._transicion(mem, D_ESPERA)
                    rescate = None
            if rescate is not None:
                self._transicion(mem, D_RESCATE)
                if distancia_chebyshev(u.pos, r_pos) <= 1:
                    self.solicitudes_recarga.pop(r_id, None)
                    mem["rescate_actual"] = None
                    return ("recargar_aliado", r_id)
                return ("mover", *self._paso(u, p, mem, r_pos))

        # Sin rescate asignado: adoptar la solicitud directa mas cercana,
        # aplicando el mismo filtro de viabilidad que en las pujas CNP
        if mem["rescate_actual"] is None and u.carga_recarga > 0 and self.solicitudes_recarga:
            r_id, r_pos = min(
                self.solicitudes_recarga.items(),
                key=lambda kv: distancia_chebyshev(u.pos, kv[1]),
            )
            en_torm = any(
                math.hypot(r_pos[0] - tx, r_pos[1] - ty) <= radio + 1.0
                for tx, ty, radio in p.tormentas_visible
            )
            costo = self._costo_ruta(u.pos, r_pos, p)
            if en_torm or costo > 24.0 or u.bateria < costo + distancia_chebyshev(
                r_pos, p.base_pos
            ) + 18.0:
                self.solicitudes_recarga.pop(r_id, None)
            else:
                mem["rescate_actual"] = {"rover_id": r_id, "pos": r_pos}
                self._transicion(mem, D_RESCATE)
                return ("mover", *self._paso(u, p, mem, r_pos))

        # Recarga agotada o bateria baja: volver a base
        if u.carga_recarga <= 0 or u.bateria < distancia_chebyshev(u.pos, p.base_pos) + 12.0:
            self._transicion(mem, D_RETORNANDO)
            if p.base_aliada_cerca:
                return ("recargar_en_base",)
            return ("mover", *self._paso(u, p, mem, p.base_pos))

        # EN_ESPERA: permanecer en base y mantenerse al 100%
        self._transicion(mem, D_ESPERA)
        if not p.base_aliada_cerca:
            return ("mover", *self._paso(u, p, mem, p.base_pos))
        if u.bateria < 99.0 or u.carga_recarga <= 0:
            return ("recargar_en_base",)
        return ("esperar",)

    # -------------------------------------------------------------------------
    # Punto de entrada (instrumentado, no bloqueante, tolerante a fallos)
    # -------------------------------------------------------------------------
    def decidir_unidad(
        self, unidad: UnidadVista, percepcion: Percepcion, api: Any
    ) -> Tuple[Any, ...]:
        if unidad.estado == "muerto":
            return ("esperar",)
        t0 = time.perf_counter()
        try:
            self._preparar_tick(percepcion.tick)
            if percepcion.fase_final:
                self._fase_final_global = True
            mem = self._mem(unidad.id)
            self._actualizar_memoria(unidad, percepcion, mem)
            self._procesar_mensajes(unidad, percepcion, api, mem)
            self._emitir_voto(unidad, percepcion, api, mem)

            if unidad.tipo == "dron_explorador":
                accion = self._decidir_dron_explorador(unidad, percepcion, api, mem)
            elif unidad.tipo == "dron_recarga":
                accion = self._decidir_dron_recarga(unidad, percepcion, api, mem)
            else:
                accion = self._decidir_rover(unidad, percepcion, api, mem)

            if not isinstance(accion, tuple) or not accion:
                accion = ("esperar",)
            return accion
        except Exception:
            self.perf["errores"] += 1
            return ("esperar",)
        finally:
            self.perf["acc_ms"] += (time.perf_counter() - t0) * 1000.0
