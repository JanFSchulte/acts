#!/usr/bin/env python3
"""Benchmark full Geant4 simulation of single minimum-bias collisions in ODD.

Simulates N single pp collisions (no pileup) through the full DD4hep geometry
with a chosen physics list and time cut, recording hits in the chosen
sensitive materials (default: the muon-system drift-tube gas, ArCO2), and
writes CSV output. Note that the time cut is applied at the end of each
Geant4 step, so hits made on a secondary's first step can lie beyond it. Meant to size
the Geant4 hit-library production: per-collision CPU time and what reaches
the muon system (particle types, times).

    geant4_minbias_benchmark.py --events 5 --physics-list FTFP_BERT_HP \\
        --kill-after-ns 1000 --output <dir>
"""
import argparse
import pathlib
import resource
import sys
import time

import acts
import acts.examples
from acts.examples.odd import getOpenDataDetector, getOpenDataDetectorDirectory
from acts.examples.simulation import (
    ParticleSelectorConfig,
    addGenParticleSelection,
    addGeant4,
    addPythia8,
)

# odd_bfield_map.py lives one directory up
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from odd_bfield_map import odd_field  # noqa: E402

u = acts.UnitConstants


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--events", type=int, default=5)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--physics-list", default="FTFP_BERT_HP")
    ap.add_argument("--kill-after-ns", type=float, default=1000.0)
    ap.add_argument("--sensitive", nargs="+", default=["ArCO2"],
                    help="materials whose volumes record hits (ArCO2: muon tubes)")
    ap.add_argument("--bfield", choices=["map", "constant"], default="map",
                    help="ODD field map with the iron return (default) or uniform 2 T")
    ap.add_argument("--record-neutrals", action="store_true",
                    help="also record neutral particles (n, gamma) crossing the tubes, for flux studies")
    ap.add_argument("--output", type=pathlib.Path, required=True)
    args = ap.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)

    odd_dir = getOpenDataDetectorDirectory()
    detector = getOpenDataDetector(odd_dir=odd_dir)
    trackingGeometry = detector.trackingGeometry()
    field = odd_field(odd_dir, args.bfield)
    rnd = acts.examples.RandomNumbers(seed=args.seed)

    s = acts.examples.Sequencer(events=args.events, numThreads=1,
                                outputDir=str(args.output))
    addPythia8(
        s,
        # Leave particles with c*tau > 10 mm (K0S, Lambda, ...) to Geant4:
        # Pythia would otherwise decay them itself and can place the decay
        # products far outside the world volume, which crashes Geant4's
        # navigation (G4VoxelNavigation on a null volume).
        hardProcess=["SoftQCD:inelastic = on",
                     "ParticleDecays:limitTau0 = on",
                     "ParticleDecays:tau0Max = 10"],
        npileup=0,
        vtxGen=acts.examples.GaussianVertexGenerator(
            mean=acts.Vector4(0, 0, 0, 0),
            stddev=acts.Vector4(0.0125 * u.mm, 0.0125 * u.mm, 55.5 * u.mm, 5.0 * u.ns),
        ),
        rnd=rnd,
    )
    # no kinematic or acceptance cuts: everything Pythia produces is
    # simulated, since forward particles and soft neutrals feed the
    # background in the muon system
    addGenParticleSelection(s, ParticleSelectorConfig())
    addGeant4(
        s,
        detector,
        trackingGeometry,
        field,
        rnd=rnd,
        physicsList=args.physics_list,
        materialMappings=args.sensitive,
        # the ~1e5-1e6 shower particles per collision without hits are not
        # needed for the hit library
        keepParticlesWithoutHits=False,
        recordHitsOfNeutrals=args.record_neutrals,
        killAfterTime=args.kill_after_ns * u.ns,
        outputDirCsv=str(args.output),
    )
    t0 = time.time()
    s.run()
    dt = time.time() - t0
    print(f"BENCHMARK {args.events} collisions, {args.physics_list}, "
          f"kill after {args.kill_after_ns} ns: {dt:.1f} s total, "
          f"{dt / args.events:.1f} s/collision (incl. setup), "
          f"peak RSS {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1e6:.2f} GB")


if __name__ == "__main__":
    main()
