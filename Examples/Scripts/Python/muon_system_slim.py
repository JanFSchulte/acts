#!/usr/bin/env python3
"""Slim ODD tau3mu / minimum-bias output down to what muon-system studies need.

Per event this keeps
  - hits.csv rows in the muon-system volumes (MUON_VOLUMES), byte-for-byte
    as written (same columns, same precision),
  - measurements.csv rows in the muon-system volumes, renumbered
    0..n-1 in their original order, and measurement-simhit-map.csv rows for
    them, with measurement_id and hit_id rewritten to point at the rows of
    the slimmed measurements.csv and hits.csv, and
  - particles.csv / particles_simulated.csv rows for particles that left a
    hit there, plus every particle of the signal vertex (SIGNAL_PV), which
    downstream code uses to find the tau3mu muons,
and drops cells.csv (unused by smearing digitization) and the
reconstruction outputs (seeds, tracks). Anything else (timing.csv, the
run-level detectors.csv geometry, ...) is kept unchanged. Events whose particles_simulated.csv is empty (rejected by
the tau3mu filter) are dropped altogether. Standard library only, so it runs
under the LCG view's python3.11 on a worker as well as anywhere else.

full_chain_odd_tau3mu.py and full_chain_odd_minbias.py call slim_dir() on
their own output unless run with --no-muon-system-only. From the command
line:

    muon_system_slim.py dir <output_dir>
        slim an output directory in place

    muon_system_slim.py tar <input.tar> <output.tar.gz>
        stream an existing production tar into a slimmed, gzipped one; this
        also drops OBJ and ROOT files, which hold every volume
"""
import argparse
import io
import os
import sys
import tarfile

# ACTS volume IDs of the ODD muon system: -z endcap, barrel, +z endcap.
# They depend on every volume the tracking geometry builds (adding the
# calorimeter volumes moved the barrel and +z endcap from 36/37 to 52/53), so
# the generation scripts call check_muon_volumes() on their geometry first.
MUON_VOLUMES = {4, 52, 53}
# Pythia8 vertex the tau3mu signal is generated at.
SIGNAL_PV = 1

CELLS_SUFFIXES = ("-cells.csv",)
RECO_SUFFIXES = (
    "-seed.csv",
    "-tracks_ckf.csv",
    "-tracks_ambi.csv",
    "-track_parameters_ckf.csv",
    "-track_parameters_ambi.csv",
)
VIS_SUFFIXES = (".obj", ".root")
HITS_SUFFIX = "-hits.csv"
MEASUREMENTS_SUFFIX = "-measurements.csv"
MAP_SUFFIX = "-measurement-simhit-map.csv"
PARTICLE_SUFFIXES = ("-particles.csv", "-particles_simulated.csv")
SIMULATED_SUFFIX = "-particles_simulated.csv"
# hits.csv and particles*.csv both start with these five columns.
N_KEY_COLUMNS = 5


def check_muon_volumes(tracking_geometry):
    """Fail unless the drift-tube volumes of tracking_geometry are MUON_VOLUMES.

    The muon tubes are the only sensitive cylinder surfaces in ODD, so the set
    of volumes holding them identifies the muon system without relying on
    volume numbering.
    """
    found = set()

    def visit(surface):
        gid = surface.geometryId
        if gid.sensitive > 0 and type(surface).__name__ == "CylinderSurface":
            found.add(gid.volume)

    tracking_geometry.visitSurfaces(visit)
    if found != MUON_VOLUMES:
        raise RuntimeError(
            f"muon_system_slim.MUON_VOLUMES is {sorted(MUON_VOLUMES)} but the "
            f"drift tubes of this geometry are in volumes {sorted(found)}; "
            "update MUON_VOLUMES and the muon entries of the digitization "
            "config to match"
        )


def event_of(name):
    return os.path.basename(name).split("-")[0]


def in_muon_system(geometry_id):
    return (int(geometry_id) >> 56) in MUON_VOLUMES


def filter_hits(text):
    """Return (kept text, particle keys with a muon-system hit,
    {old hit row: new hit row}, n_in, n_out).

    measurement-simhit-map.csv refers to hits by their row in hits.csv.
    """
    lines = text.splitlines(keepends=True)
    header = lines[0].rstrip("\r\n").split(",")
    gid_col = header.index("geometry_id")
    out = [lines[0]]
    keys = set()
    rows = {}
    for row, line in enumerate(lines[1:]):
        fields = line.split(",", gid_col + 1)
        if in_muon_system(fields[gid_col]):
            rows[row] = len(out) - 1
            out.append(line)
            keys.add(tuple(fields[:N_KEY_COLUMNS]))
    return "".join(out), keys, rows, len(lines) - 1, len(out) - 1


def filter_measurements(text):
    """Return (kept text, {old measurement_id: new measurement_id})."""
    lines = text.splitlines(keepends=True)
    header = lines[0].rstrip("\r\n").split(",")
    assert header[0] == "measurement_id"
    gid_col = header.index("geometry_id")
    out = [lines[0]]
    ids = {}
    for line in lines[1:]:
        fields = line.split(",", gid_col + 1)
        if in_muon_system(fields[gid_col]):
            new = len(out) - 1
            ids[int(fields[0])] = new
            out.append(str(new) + line[len(fields[0]):])
    return "".join(out), ids


def filter_map(text, measurement_ids, hit_rows):
    lines = text.splitlines(keepends=True)
    assert lines[0].rstrip("\r\n") == "measurement_id,hit_id"
    out = [lines[0]]
    for line in lines[1:]:
        measurement, hit = line.rstrip("\r\n").split(",")
        measurement, hit = int(measurement), int(hit)
        if measurement in measurement_ids and hit in hit_rows:
            out.append(f"{measurement_ids[measurement]},{hit_rows[hit]}\n")
    return "".join(out)


def filter_particles(text, keys):
    lines = text.splitlines(keepends=True)
    out = [lines[0]]
    for line in lines[1:]:
        fields = line.split(",", N_KEY_COLUMNS)
        key = tuple(fields[:N_KEY_COLUMNS])
        if int(key[0]) == SIGNAL_PV or key in keys:
            out.append(line)
    return "".join(out)


def empty_events(folder, names):
    empty = set()
    for name in names:
        if name.endswith(SIMULATED_SUFFIX):
            with open(os.path.join(folder, name)) as fh:
                fh.readline()
                if not fh.readline():
                    empty.add(event_of(name))
    return empty


def rewrite(path, fn):
    with open(path) as fh:
        text = fn(fh.read())
    with open(path, "w") as fh:
        fh.write(text)


def slim_dir(folder, keep_reco=False):
    """Slim an output directory in place. OBJ and ROOT files are left alone;
    their own --output-obj/--output-root switches decide whether they exist.
    """
    folder = str(folder)
    drop = CELLS_SUFFIXES + (() if keep_reco else RECO_SUFFIXES)
    names = sorted(os.listdir(folder))
    empty = empty_events(folder, names)
    keys_by_event = {}
    hit_rows_by_event = {}
    measurement_ids_by_event = {}
    n_in = n_out = n_meas = 0
    # hits and measurements first: the map and the particle tables depend
    # on what was kept from them.
    for name in names:
        path = os.path.join(folder, name)
        ev = event_of(name)
        if name.startswith("event") and ev in empty:
            os.remove(path)
        elif name.endswith(drop):
            os.remove(path)
        elif name.endswith(HITS_SUFFIX):
            with open(path) as fh:
                kept, keys, rows, a, b = filter_hits(fh.read())
            with open(path, "w") as fh:
                fh.write(kept)
            keys_by_event[ev] = keys
            hit_rows_by_event[ev] = rows
            n_in += a
            n_out += b
        elif name.endswith(MEASUREMENTS_SUFFIX):
            with open(path) as fh:
                kept, ids = filter_measurements(fh.read())
            with open(path, "w") as fh:
                fh.write(kept)
            measurement_ids_by_event[ev] = ids
            n_meas += len(ids)
    for name in names:
        path = os.path.join(folder, name)
        ev = event_of(name)
        if ev in empty:
            continue
        if name.endswith(MAP_SUFFIX):
            rewrite(path, lambda t: filter_map(
                t, measurement_ids_by_event.get(ev, {}), hit_rows_by_event.get(ev, {})))
        elif name.endswith(PARTICLE_SUFFIXES):
            rewrite(path, lambda t: filter_particles(t, keys_by_event.get(ev, set())))
    print(
        f"muon_system_slim: kept {len(keys_by_event)} events "
        f"(dropped {len(empty)} empty), {n_out}/{n_in} hits, "
        f"{n_meas} measurements"
    )


def add_text(tar, member, text):
    data = text.encode()
    info = tarfile.TarInfo(member.name)
    info.size = len(data)
    info.mtime = member.mtime
    info.mode = member.mode
    tar.addfile(info, io.BytesIO(data))


def slim_tar(src, dst):
    # Members come in directory order, not grouped by event, so particle
    # tables and measurement maps are held back until every hits and
    # measurements file has been seen.
    drop = CELLS_SUFFIXES + RECO_SUFFIXES + VIS_SUFFIXES
    tmp = dst + ".part"
    keys_by_event = {}
    hit_rows_by_event = {}
    measurement_ids_by_event = {}
    pending = []
    n_in = n_out = n_meas = 0
    with tarfile.open(src, "r|") as tin, tarfile.open(tmp, "w:gz") as tout:
        for m in tin:
            ev = event_of(m.name)
            if not m.isfile():
                tout.addfile(m)
            elif m.name.endswith(drop):
                continue
            elif m.name.endswith(HITS_SUFFIX):
                kept, keys, rows, a, b = filter_hits(tin.extractfile(m).read().decode())
                add_text(tout, m, kept)
                keys_by_event[ev] = keys
                hit_rows_by_event[ev] = rows
                n_in += a
                n_out += b
            elif m.name.endswith(MEASUREMENTS_SUFFIX):
                kept, ids = filter_measurements(tin.extractfile(m).read().decode())
                add_text(tout, m, kept)
                measurement_ids_by_event[ev] = ids
                n_meas += len(ids)
            elif m.name.endswith(PARTICLE_SUFFIXES + (MAP_SUFFIX,)):
                pending.append((m, tin.extractfile(m).read().decode()))
            else:
                tout.addfile(m, tin.extractfile(m))
        for m, text in pending:
            ev = event_of(m.name)
            if m.name.endswith(MAP_SUFFIX):
                text = filter_map(
                    text, measurement_ids_by_event.get(ev, {}), hit_rows_by_event.get(ev, {}))
            else:
                text = filter_particles(text, keys_by_event.get(ev, set()))
            add_text(tout, m, text)
    os.replace(tmp, dst)
    print(
        f"muon_system_slim: {src} -> {dst}: {len(keys_by_event)} events, "
        f"kept {n_out}/{n_in} hits, {n_meas} measurements"
    )


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="mode", required=True)
    d = sub.add_parser("dir")
    d.add_argument("folder")
    t = sub.add_parser("tar")
    t.add_argument("src")
    t.add_argument("dst")
    args = ap.parse_args()
    if args.mode == "dir":
        slim_dir(args.folder)
    else:
        slim_tar(args.src, args.dst)


if __name__ == "__main__":
    sys.exit(main())
