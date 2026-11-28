import os, random
os.environ["SDL_VIDEODRIVER"] = "dummy"
os.environ["SDL_AUDIODRIVER"] = "dummy"
import pygame
import simulador as S

for seed in [42, 7, 123, 2024, 1, 99, 555, 777, 31]:
    random.seed(seed)
    sim = S.SimuladorMarte()
    while not sim.simulacion_terminada:
        sim.actualizar(0.12)
    rank = sim.obtener_ranking()
    line = f"seed {seed}: "
    for pos, e in enumerate(rank, 1):
        line += f"[{pos}] {e['letra']} R={e['ratio']:.4f} rec={e['recursos']} bat={e['bateria']:.0f} act={e['activas']} | "
    print(line, flush=True)
    try:
        print("  perfA:", sim.equipos["A"].resumen_perf(), flush=True)
    except Exception:
        pass
