#!/usr/bin/env python3
"""Build the material-mapping configuration for ODD + muon system.

ODD's own config/odd-material-mapping-config.json selects only tracker
surfaces, using the volume numbering from before the muon system was added
(which shifted every tracker volume ID). This script takes a geometry dump of
the current tracking geometry (JsonMaterialWriter output, see
--help) and produces a config that

  - carries over every surface ODD maps material onto, matched by surface
    type, bounds and position rather than by geometry ID, with the same
    binning, and
  - adds the solenoid and the calorimeters: onto the passive layers of the
    ECal/HCal barrel and endcap tracking volumes (one cylinder per barrel,
    several discs per endcap; this needs the ODD fork's calo-passive-layers
    XML and an ACTS whose DD4hep conversion builds polyhedral passive layers
    and endcap discs), plus the disc layers of the gap volumes around them.

  - adds the approach surfaces of the muon stations (inner/outer cylinder of
    each barrel station, the discs in front of and behind each endcap
    layer), which carry the iron return yoke between the stations and the
    chambers' own material.

All layers of those volumes are marked; navigation layers among them are
never visited by the mapper and simply stay empty. The mapper gives each
material step to the nearest target surface; with targets on both sides of
every station, yoke iron lands between the stations it sits between, and
calorimeter material stays in front of the first station (the stations'
layer surfaces themselves are not targets).

Usage:
    make_material_mapping_config.py <geometry-map.json> <odd-material-mapping-config.json> <output.json>
"""
import json
import sys

SOLENOID_VOLUME = "Solenoid::Barrel"
CALO_VOLUME_PREFIXES = ("ECalBarrel::", "HCalBarrel::", "ECalEndcap::", "HCalEndcap::")
ENDCAP_GAP_VOLUMES = ("MuonSpectrometer::fGap", "MuonSpectrometer::sGap")
MUON_VOLUMES = ("MuonSpectrometer::Barrel", "MuonSpectrometer::NegativeEndcap",
                "MuonSpectrometer::PositiveEndcap")
# the chambers sit in 16 phi sectors (10 in the outer endcap layers)
MUON_PHI_BINS = 32


def kind(entry):
    for k in ("boundary", "approach", "sensitive"):
        if k in entry:
            return k
    return "layer"


def signature(entry):
    v = entry["value"]
    t = v["transform"]["translation"] or [0.0, 0.0, 0.0]
    return (v["type"], v["bounds"]["type"],
            tuple(round(x, 0) for x in v["bounds"]["values"][:2]),
            round(t[2], 0), kind(entry))


MATCH_TOLERANCE = 6.0  # mm, summed over the two leading bounds and z


def distance(a, b):
    va, vb = a["value"], b["value"]
    ta = va["transform"]["translation"] or [0.0, 0.0, 0.0]
    tb = vb["transform"]["translation"] or [0.0, 0.0, 0.0]
    return (sum(abs(x - y) for x, y in zip(va["bounds"]["values"][:2], vb["bounds"]["values"][:2]))
            + abs(ta[2] - tb[2]))


def binning(phi_bins, axis, n_bins, lo, hi, closed_phi=True):
    return {
        "binningdata": [
            {"bins": phi_bins, "min": -3.1415927410125732, "max": 3.1415927410125732,
             "option": "closed" if closed_phi else "open", "type": "equidistant",
             "value": "AxisPhi"},
            {"bins": n_bins, "min": lo, "max": hi, "option": "open",
             "type": "equidistant", "value": axis},
        ]
    }


def proto(bin_utility):
    return {"binUtility": bin_utility, "mapMaterial": True,
            "mappingType": "Default", "type": "proto"}


def main():
    geo_path, odd_path, out_path = sys.argv[1:4]
    geo = json.load(open(geo_path))
    odd = json.load(open(odd_path))

    names = {e["volume"]: e["value"]["NAME"] for e in geo["Volumes"]["entries"]}
    surfaces = geo["Surfaces"]["entries"]
    selected = {}  # geo_id -> (entry, material, origin)

    # 1. ODD's tracker choices, matched geometrically. The muon-system fork
    # moves some tracker volume envelopes by a few mm (layer z, approach
    # cylinder centring, long-strip endcap rmax), so match each ODD surface
    # to the nearest current surface of the same kind and type instead of
    # requiring identical numbers, within MATCH_TOLERANCE.
    unmatched = []
    worst = 0.0
    for o in odd["Surfaces"]["entries"]:
        mat = o["value"].get("material", {})
        if not mat.get("mapMaterial"):
            continue
        best = None
        for s in surfaces:
            if kind(s) != kind(o) or s["value"]["type"] != o["value"]["type"]:
                continue
            d = distance(s, o)
            if best is None or d < best[0]:
                best = (d, s)
        if best is None or best[0] > MATCH_TOLERANCE or best[1]["value"]["geo_id"] in selected:
            unmatched.append((o["volume"], kind(o), signature(o), best and round(best[0], 1)))
            continue
        worst = max(worst, best[0])
        selected[best[1]["value"]["geo_id"]] = (best[1], mat, "odd")

    # 2. solenoid, calorimeter regions and muon-station approach surfaces
    for s in surfaces:
        name = names.get(s["volume"], "")
        v = s["value"]
        b = v["bounds"]["values"]
        k = kind(s)
        gid = v["geo_id"]
        if gid in selected:
            continue
        if name in MUON_VOLUMES and k == "approach":
            if v["type"] == "CylinderSurface":
                selected[gid] = (s, proto(binning(MUON_PHI_BINS, "AxisZ", 144, -b[1], b[1])), "muon station")
            elif v["type"] == "DiscSurface":
                selected[gid] = (s, proto(binning(MUON_PHI_BINS, "AxisR", 60, b[0], b[1])), "muon station")
            continue
        if k not in ("layer", "boundary"):
            continue
        if name == SOLENOID_VOLUME and k == "layer" and v["type"] == "CylinderSurface":
            # thin cylinder: fine z binning, no phi structure
            selected[gid] = (s, proto(binning(1, "AxisZ", 100, -b[1], b[1])), "solenoid")
        elif name.startswith(CALO_VOLUME_PREFIXES) and k == "layer" and v["type"] == "CylinderSurface":
            selected[gid] = (s, proto(binning(1, "AxisZ", 144, -b[1], b[1])), "barrel calorimeter")
        elif ((name.startswith(CALO_VOLUME_PREFIXES) or name in ENDCAP_GAP_VOLUMES)
              and k == "layer" and v["type"] == "DiscSurface"):
            selected[gid] = (s, proto(binning(1, "AxisR", 60, b[0], b[1])), "endcap calorimeter")

    out_entries = []
    for gid, (s, mat, origin) in sorted(selected.items()):
        e = json.loads(json.dumps(s))
        e["value"]["material"] = mat
        out_entries.append(e)
    out = {
        "Surfaces": {"acts-geometry-hierarchy-map": geo["Surfaces"]["acts-geometry-hierarchy-map"],
                     "entries": out_entries},
        "Volumes": {"acts-geometry-hierarchy-map": geo["Volumes"]["acts-geometry-hierarchy-map"],
                    "entries": []},
    }
    json.dump(out, open(out_path, "w"), indent=1)

    from collections import Counter
    per = Counter((names[s["volume"]], origin) for s, _, origin in selected.values())
    for (name, origin), n in sorted(per.items()):
        print(f"  {n:3d}  {origin:22s} {name}")
    print(f"{len(out_entries)} surfaces selected; {len(unmatched)} ODD entries unmatched; "
          f"largest ODD match offset {worst:.1f} mm")
    for u in unmatched:
        print("  unmatched:", u)


if __name__ == "__main__":
    main()
