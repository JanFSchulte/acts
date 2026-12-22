#!/usr/bin/env python3
"""Record and map material for ODD + muon system (needs a Geant4-enabled build).

The ODD is taken from $ODD_PATH (set by this_odd.sh; point it at another
checkout of the ODD fork to work on a modified geometry). Steps:

    odd_muon_material.py dump --output <dir>
        Write <dir>/geometry-map.json, the tracking geometry's surfaces and
        volumes, as input for make_material_mapping_config.py.

    odd_muon_material.py record --events N --tracks M --seed S --output <dir>
        Shoot geantinos through the full DD4hep geometry (tracker, solenoid,
        calorimeters, muon system) with Geant4 and write every material step
        to <dir>/geant4_material_tracks.root. Run several with different
        --seed in parallel and merge them with hadd.

    odd_muon_material.py map --config <mapping-config.json> --input <dir> --output <dir>
        Project the recorded steps onto the surfaces the mapping config marks
        with mapMaterial and write <output>/odd-muon-material-map.json.

    odd_muon_material.py to-root --input <map.json> --output <maps.root>
        Convert the map to the ROOT format the ODD loads by default from
        data/odd-material-maps.root.
"""
import argparse
import os
import sys
from pathlib import Path

import acts
import acts.examples
from acts.examples.odd import getOpenDataDetector, getOpenDataDetectorDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def dump(args):
    # No material: only the structure is needed.
    detector = getOpenDataDetector(
        odd_dir=getOpenDataDetectorDirectory(),
        materialDecorator=acts.IMaterialDecorator.fromFile(
            getOpenDataDetectorDirectory() / "data/odd-material-maps.root"
        ),
    )
    os.makedirs(args.output, exist_ok=True)
    cfg = acts.MaterialMapJsonConverter.Config(
        processSensitives=False,  # ~69k muon tubes, never mapping targets
        processApproaches=True,
        processRepresenting=True,
        processBoundaries=True,
        processVolumes=True,
        processNonMaterial=True,
        context=acts.GeometryContext(),
    )
    acts.examples.JsonMaterialWriter(
        level=acts.logging.INFO,
        converterCfg=cfg,
        fileName=os.path.join(args.output, "geometry-map"),
        writeFormat=acts.examples.JsonFormat.Json,
    ).write(detector.trackingGeometry())


def record(args):
    from material_recording import runMaterialRecording

    # Geant4 uses the DD4hep materials directly; the tracking-geometry
    # material decorator plays no role in recording.
    detector = getOpenDataDetector(odd_dir=getOpenDataDetectorDirectory())
    os.makedirs(args.output, exist_ok=True)
    s = acts.examples.Sequencer(events=args.events, numThreads=1)
    runMaterialRecording(
        detector=detector,
        outputDir=args.output,
        tracksPerEvent=args.tracks,
        s=s,
        etaRange=(-args.eta, args.eta),
        seed=args.seed,
        # The cavern lies outside the tracking geometry; the mapper would
        # fold its concrete onto the outermost muon surfaces.
        excludeMaterials=["Air", "Vacuum", "Concrete"],
    ).run()


def map_material(args):
    from material_mapping import runMaterialMapping

    detector = getOpenDataDetector(
        odd_dir=getOpenDataDetectorDirectory(),
        materialDecorator=acts.IMaterialDecorator.fromFile(args.config),
    )
    os.makedirs(args.output, exist_ok=True)
    runMaterialMapping(
        detector.trackingGeometry(),
        detector.contextDecorators(),
        outputDir=args.output,
        inputDir=args.input,
        mapName="odd-muon-material-map",
        mapSurface=True,
        mapVolume=False,
        s=acts.examples.Sequencer(numThreads=1),
        # The per-step validation output is ~100 kB per track; only write it
        # for small validation samples.
        writeMappedTracks=args.write_mapped_tracks,
    ).run()


def to_root(args):
    detector = getOpenDataDetector(
        odd_dir=getOpenDataDetectorDirectory(),
        materialDecorator=acts.IMaterialDecorator.fromFile(args.input),
    )
    acts.examples.RootMaterialWriter(
        level=acts.logging.INFO, filePath=args.output
    ).write(detector.trackingGeometry())


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="mode", required=True)
    d = sub.add_parser("dump")
    d.add_argument("--output", required=True)
    r = sub.add_parser("record")
    r.add_argument("--events", type=int, default=100)
    r.add_argument("--tracks", type=int, default=1000, help="geantinos per event")
    r.add_argument("--eta", type=float, default=4.0, help="record |eta| < this")
    r.add_argument("--seed", type=int, default=228)
    r.add_argument("--output", required=True)
    m = sub.add_parser("map")
    m.add_argument("--config", required=True, help="mapping config from make_material_mapping_config.py")
    m.add_argument("--input", required=True, help="directory with geant4_material_tracks.root")
    m.add_argument("--output", required=True)
    m.add_argument("--write-mapped-tracks", action="store_true",
                   help="also write <map>_tracks.root (large; for validation samples)")
    t = sub.add_parser("to-root")
    t.add_argument("--input", required=True, help="odd-muon-material-map.json from map")
    t.add_argument("--output", required=True)
    args = ap.parse_args()
    {"dump": dump, "record": record, "map": map_material, "to-root": to_root}[args.mode](args)


if __name__ == "__main__":
    main()
