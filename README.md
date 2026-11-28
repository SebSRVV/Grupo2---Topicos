# Grupo 2 — Simulación Multiagente en Marte

Trabajo final de **Tópicos en Ciencias de la Computación** (UPC, ciclo 202-0).
Docente: Willy Gustavo Ugarte Rojas.

## ¿Qué es este proyecto?

Una simulación competitiva en Pygame donde 4 equipos de agentes autónomos
exploran la superficie de Marte, recolectan hielo y lo depositan en su base.
Cada equipo controla 50 unidades: rovers recolectores, drones exploradores y
drones de recarga, todos con batería limitada y bajo la amenaza de tormentas
móviles. Gana el equipo con mejor ratio **recursos en base / batería usada**.

## ¿Qué hicimos?

Implementamos `Equipo2.py`, un equipo completo que hereda de `EquipoBase` e
integra los 6 temas del curso:

- **Memoria espacial**: el equipo recuerda dónde vio hielo, restos y
  tormentas, y olvida la información vieja o desmentida.
- **Decisión (FSM + utilidad)**: cada unidad tiene una máquina de estados por
  rol y elige sus objetivos con una función de utilidad que pondera ganancia,
  costo de viaje, oportunidad y riesgo de tormentas.
- **Comunicación FIPA-ACL**: las unidades se reportan hallazgos y piden ayuda
  con mensajes formales, controlando el gasto (cada mensaje cuesta batería).
- **Contract Net**: subastas internas para repartir vetas, restos y rescates
  sin duplicar viajes.
- **Votación (Copeland)**: el equipo vota periódicamente entre 4 políticas
  globales (expansión, ahorro, supervivencia, repliegue) que ajustan su
  comportamiento según la situación de la partida.
- **Rendimiento**: ~0.5 ms por turno en promedio (límite exigido: 40 ms).

## Resultados

**FALTA REALIZAR TESTING**

## Estructura

```
simulador.py    Motor de la simulación (no modificar)
equipo_base.py  Clase base proporcionada por el curso
Equipo2.py      Nuestra implementación (entregable)
Documentos/     Enunciado y reporte del trabajo (Word)
```

## Cómo ejecutar

Requisitos: Python 3.10+ y Pygame.

```bash
pip install pygame
python simulador.py
```

Se abre la ventana de la simulación y los 4 equipos compiten hasta que el
hielo se agota; al final se muestra el ranking por ratio.

## Notas

- `simulador.py` carga `Equipo2.py`…`equipoD.py` automáticamente; los equipos
  que no existen usan `EquipoBase`.
- Si tu letra asignada no es A, renombra el archivo a `equipoX.py` y la clase
  a `EquipoX`.
- El detalle técnico completo (arquitectura, fórmulas, protocolos y
  profiling) está en `Informe_Equipo2.md`.
