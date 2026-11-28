"""Torneo headless: corre el simulador con varias semillas y resume el ranking.

Uso: python _torneo.py   (carga equipoA.py y EquipoBase en las demas esquinas)
"""
import os
import random

os.environ["SDL_VIDEODRIVER"] = "dummy"
os.environ["SDL_AUDIODRIVER"] = "dummy"

import simulador as S  # noqa: E402  (requiere las variables SDL de arriba)

for seed in [42, 7, 123, 2024, 1, 99, 555, 777, 31]:
    random.seed(seed)
    sim = S.SimuladorMarte()
    while not sim.simulacion_terminada:
        sim.actualizar(0.12)
    rank = sim.obtener_ranking()
    line = f"seed {seed}: "
    for pos, e in enumerate(rank, 1):
        line += (
            f"[{pos}] {e['letra']} R={e['ratio']:.4f} rec={e['recursos']} "
            f"bat={e['bateria']:.0f} act={e['activas']} | "
        )
    print(line, flush=True)
    equipo_a = sim.equipos["A"]
    if hasattr(equipo_a, "resumen_perf"):
        print("  perfA:", equipo_a.resumen_perf(), flush=True)
