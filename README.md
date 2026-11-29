# Grupo 2 — Simulación Multiagente en Marte

Trabajo final de **Tópicos en Ciencias de la Computación** (UPC).

## ¿Qué es este proyecto?

Una simulación competitiva en Pygame donde 4 facciones de agentes autónomos
exploran Marte, recolectan hielo y lo depositan en su base. Cada facción
controla rovers recolectores, drones exploradores y drones de recarga, todos
con batería limitada y bajo tormentas móviles. Gana la facción con mejor
**Ratio = recursos en base / batería total usada**.

> El enunciado especifica 100 unidades por facción (60 rovers, 30
> exploradores, 10 recargadores); el `simulador.py` entregado por el curso
> crea 50 (30 / 15 / 5). Nuestro equipo funciona con ambas configuraciones y
> los resultados de abajo usan el simulador entregado, sin modificar.

## ¿Qué hicimos?

Implementamos `equipoA.py` (clase `EquipoA`, hereda de `EquipoBase`), que
integra los 6 temas del curso:

- **Memoria espacial (S1)**: cada unidad mantiene sus propias creencias sobre
  vetas de hielo, restos y pedidos de rescate, con invalidación al revisitar,
  confirmación de agotamiento por aliados, decaimiento temporal y olvido por
  TTL. Los exploradores se reparten el mapa en 15 sectores fijos.
- **Decisión (S2)**: FSM explícita por rol y función de utilidad
  `U(s,a) = w1·g − w2·c + w3·o − w4·r` (ganancia, costo de ruta, oportunidad
  de carroña y riesgo de tormenta), con evasión de tormentas predichas.
- **Comunicación FIPA-ACL (S3)**: mensajes con `performative`, `sender`,
  `conversation_id`, `ontology` y `content`; auxilio por REQUEST/CNP con
  confirmación AGREE o FAILURE; filtros anti-saturación (umbral, cooldown,
  deduplicación, reportes por lote, unicast).
- **Contract Net (S4)**: subastas para vetas, restos y rescates, con pujas
  por distancia, batería, carga libre y exposición a tormentas, y
  preselección de candidatos cercanos.
- **Elección social (S5)**: votación periódica por Copeland entre 4 políticas
  (expansión, ahorro, supervivencia, repliegue) que re-ponderan la utilidad y
  los umbrales de comunicación.
- **Rendimiento (S6)**: ejecución no bloqueante, caché por tick y profiling
  con `time.perf_counter()`.

**Regla de integridad:** los hallazgos remotos solo viajan por mensajes de
`api` (con su costo de −0,5 %). Lo único compartido entre unidades es la
pizarra de contratos CNP (quién tiene asignado qué), la urna electoral y el
profiling; ninguno transporta la ubicación de recursos.

## Resultados

Torneo de 9 semillas contra el `EquipoBase` del curso en las otras 3
esquinas (`_torneo.py`):

| Métrica | Valor |
|---|---|
| Ratio medio del Equipo A | 0,0173 (mejor rival medio: 0,0143) |
| Posición media | 1,22 (1.º en 7 de 9 semillas) |
| Partidas finalizadas sin errores | 9 / 9 |
| Latencia por turno, flota entregada (50 unidades) | media 1,03 ms · p95 3,06 ms · p99 4,25 ms · máx 14,66 ms (límite: 40 ms) |
| Latencia por turno, flota del enunciado (100 unidades) | media 2,92 ms · p95 7,83 ms · p99 11,43 ms |

Con 100 unidades, 2 de 5496 turnos superan los 40 ms: son pausas aisladas
del recolector de basura de Python (al desactivarlo en la medición el máximo
baja a 32,97 ms), no costo de la lógica del equipo.

## Estructura

```
simulador.py    Motor de la simulación entregado por el curso (sin modificar)
equipo_base.py  Clase base proporcionada por el curso
equipoA.py      Nuestra implementación (entregable)
_torneo.py      Torneo headless con 9 semillas
```

## Cómo ejecutar

Requisitos: Python 3.10+ y Pygame.

```bash
pip install pygame
python simulador.py
```

Se abre la ventana de la simulación y las 4 facciones compiten hasta que se
agota el hielo; al final se muestra el ranking por Ratio.

Para el torneo sin ventana:

```bash
python _torneo.py
```
