#!/usr/bin/env python3
"""Calibrate the ODD muon-system pileup background to CMS hit rates.

Even with a CMS-like yoke, forward shielding and cavern, ODD's Geant4
particle fluxes at the muon stations differ from CMS (and its 6-8 cm drift
tubes convert a given flux into more hits than CMS chambers). So that the
tubes "behave like CMS", the mixer keeps each pileup contribution in a tube
with a per-region probability that brings the pileup hit rate to the CMS
one. Signal and noise are not touched.

  targets   CMS background hit rates (Hz/cm^2 at the chosen PU) per region:
            - barrel: CMS DT ZeroBias data per station and wheel (the
              luminosity slope of each wheel's rate, hot cells excluded),
              extrapolated linearly in pileup and to the HL-LHC bunch
              count; ODD stations 1/2/3 are compared with MB1/MB2/MB4 and
              ODD |z| with the wheels in proportion to the barrel length;
            - endcap: CMS CSC ZeroBias station averages (wire digis in the
              400 ns readout) distributed in |eta| like the photon flux of
              the CMS Phase-2 muon TDR (CMS-TDR-016, Fig. 2.4; photons make
              most background hits), out to |eta| = 2.8 (ME0).

  keep      per-tube keep fractions = target / ODD library pileup hit rate
            of the tube's region; written as an .npz for
            muon_pu_mixer.py mix --calibration.

    muon_bkg_calibration.py targets --zb-dir <cmssw-bkg/zb> --output targets.json
    muon_bkg_calibration.py keep --targets targets.json --detectors detectors.csv \\
        --library 'DIR/*.npz' --output calibration.npz
"""
import argparse
import glob
import json
import sys

import numpy as np
import pandas as pd

from muon_system_slim import MUON_VOLUMES

LHC_BUNCHES_2024 = 2352       # filled bunches in the ZeroBias fill (assumed)
HL_LHC_BUNCHES = 2760
REV_HZ = 11245.0
DT_WINDOW_S = 1275e-9
CSC_WINDOW_S = 400e-9
# CMS DT wheel boundaries in |z| (m) and barrel half length
CMS_WHEEL_Z = [0.0, 1.33, 3.98, 6.6]
# ODD barrel station -> CMS DT station, ODD endcap station -> CMS CSC station
BARREL_STATION = {1: 1, 2: 2, 3: 4}
# CSC station z (m) for converting the TDR r-dependence into |eta|
CSC_Z = {1: 6.6, 2: 8.3, 3: 9.5, 4: 10.4}
# TDR Fig. 2.4 photon flux (cm^-2 s^-1, 5e34) vs r (m) per CSC station, read
# off the log-scale plots; ME1 includes the ME0/GE1/1 curve at small r.
TDR_PHOTON = {
    1: [(0.55, 3e6), (0.7, 1e6), (0.8, 4e5), (1.0, 1.7e5), (1.5, 6e4), (2.0, 4e4), (2.6, 2e4),
        (2.8, 4e3), (4.0, 2.5e3), (5.5, 1e3), (6.5, 2.5e3)],
    2: [(1.5, 3.5e4), (2.0, 2.3e4), (3.0, 1e4), (4.0, 4e3), (5.0, 2.3e3), (6.0, 2e3), (6.8, 3.8e3)],
    3: [(1.7, 2e4), (2.0, 1.8e4), (3.0, 1.2e4), (4.0, 6e3), (5.0, 3e3), (6.0, 2.8e3), (7.0, 4e3)],
    4: [(1.8, 1.7e4), (2.5, 1.4e4), (3.0, 1.2e4), (4.0, 8e3), (5.0, 5.5e3), (6.0, 5e3), (7.0, 5.5e3)],
}
ENDCAP_ETA = [1.0, 1.2, 1.4, 1.6, 1.8, 2.0, 2.2, 2.4, 2.6, 2.8]
CSC_ETA = (0.9, 2.4)
MAX_ABS_ETA = 2.8


def photon_shape(station, r_m):
    pts = np.array(TDR_PHOTON[station])
    # extrapolate log-linearly beyond the read-off range
    lr, lf = np.log(pts[:, 0]), np.log(pts[:, 1])
    x = np.log(np.asarray(r_m, float))
    y = np.interp(x, lr, lf)
    lo, hi = x < lr[0], x > lr[-1]
    y[lo] = lf[0] + (x[lo] - lr[0]) * (lf[1] - lf[0]) / (lr[1] - lr[0])
    y[hi] = lf[-1] + (x[hi] - lr[-1]) * (lf[-1] - lf[-2]) / (lr[-1] - lr[-2])
    return np.exp(y)


def targets(args):
    zb = args.zb_dir
    cells = json.load(open(f"{zb}/ana_cells.json"))
    geo = pd.read_csv(f"{zb}/muon_geometry_384565.csv")
    evb = np.array(cells["events_per_pu_bin"], float)
    pu = np.array([e["pu"] for e in cells["events"]])
    edges = cells["pu_bin_edges"]
    pu_mean = np.array([pu[(pu >= lo) & (pu < hi)].mean() for lo, hi in zip(edges[:-1], edges[1:])])
    scale = args.pu * HL_LHC_BUNCHES / LHC_BUNCHES_2024   # per-PU slope -> PU, bunch count

    # barrel: DT per (station, |wheel|), luminosity slope, hot cells excluded
    dt = geo[geo["sub"] == "DT"].set_index("rawid")
    cc = cells["cell_counts"]["DT"]
    keys = np.array([int(k) for k in cc])
    cnt = np.array([cc[k] for k in cc], float)
    raw = keys >> 12
    ok = np.isin(raw, dt.index)
    raw, cnt = raw[ok], cnt[ok]
    st = dt.station.reindex(raw).to_numpy()
    wh = np.abs(dt.ring.reindex(raw).to_numpy())
    rate = cnt[:, -1] / evb[-1]
    hot = np.zeros(len(rate), bool)
    for s in np.unique(st):
        m = st == s
        hot[m] = rate[m] > 20 * np.median(rate[m])
    barrel = {}
    for s in (1, 2, 3, 4):
        for w in (0, 1, 2):
            m = (st == s) & (wh == w) & ~hot
            y = cnt[m].sum(axis=0) / evb
            slope = np.polyfit(pu_mean, y, 1)[0]                # hits/event per PU
            area = dt[(dt.station == s) & (dt.ring.abs() == w)].area_cm2.sum()
            barrel[f"{s},{w}"] = slope / DT_WINDOW_S / area * scale
    # endcap: CSC station averages (all of the rate is luminosity-driven)
    ev = json.load(open(f"{zb}/ana_all.json"))["events"]
    pu_all = np.array([e["pu"] for e in ev])
    csc = geo[geo["sub"] == "CSCwire"]
    endcap = {}
    for s in (1, 2, 3, 4):
        n = np.array([e["counts"].get("CSCwire", {}).get(str(s), 0) for e in ev], float)
        slope = np.sum(n) / np.sum(pu_all)                      # proportional to PU
        area = csc[csc.station == s].area_cm2.sum()
        avg = slope / CSC_WINDOW_S / area * scale
        # distribute in |eta| like the TDR photon flux, normalised over the
        # CSC coverage (area-weighted in r)
        z = CSC_Z[s]
        r_lo, r_hi = z / np.sinh(CSC_ETA[1]), z / np.sinh(CSC_ETA[0])
        rr = np.linspace(r_lo, r_hi, 400)
        norm = np.sum(photon_shape(s, rr) * rr) / np.sum(rr)
        for lo, hi in zip(ENDCAP_ETA[:-1], ENDCAP_ETA[1:]):
            eta = np.linspace(lo, hi, 50)
            rr = z / np.sinh(eta)
            endcap[f"{s},{lo:.1f}-{hi:.1f}"] = float(avg * np.mean(photon_shape(s, rr)) / norm)
    out = {"pu": args.pu, "units": "Hz/cm2", "barrel_station_wheel": barrel, "endcap_station_eta": endcap,
           "notes": "barrel: CMS DT ZeroBias per station,|wheel| slope x PU x bunches; endcap: CMS CSC "
                    "ZeroBias station average x TDR photon-flux shape in |eta|"}
    json.dump(out, open(args.output, "w"), indent=1)
    print(f"barrel targets (Hz/cm2 at PU {args.pu:.0f}), station: wheel 0 / 1 / 2")
    for s in (1, 2, 3, 4):
        print(f"  MB{s}: " + " / ".join(f"{barrel[f'{s},{w}']:.2f}" for w in (0, 1, 2)))
    print("endcap targets (Hz/cm2), station: |eta| bins " + " ".join(f"{lo:.1f}" for lo in ENDCAP_ETA[:-1]))
    for s in (1, 2, 3, 4):
        print(f"  ME{s}: " + " ".join(f"{endcap[f'{s},{lo:.1f}-{hi:.1f}']:.3g}"
                                    for lo, hi in zip(ENDCAP_ETA[:-1], ENDCAP_ETA[1:])))


def odd_regions(detectors):
    """Region key per ODD tube, and the tube table (area in cm^2)."""
    d = pd.read_csv(detectors, dtype={"geometry_id": np.uint64})
    d = d[d.volume_id.isin(MUON_VOLUMES) & (d.module_id > 0)].sort_values("geometry_id").reset_index(drop=True)
    d["area"] = (2 * d.bound_param1) * (2 * (2 * d.bound_param0 - 1)) / 100.0
    lay = d.layer_id
    barrel = d.volume_id == 52
    st = np.where(barrel, lay // 2, np.where(d.volume_id == 53, lay // 2, 5 - lay // 2))
    aeta = np.abs(np.arcsinh(d.cz / np.hypot(d.cx, d.cy)))
    zmax = d[barrel].cz.abs().max() + d[barrel].bound_param1.max()
    wheel = np.digitize(d.cz.abs() / zmax * CMS_WHEEL_Z[-1], CMS_WHEEL_Z[1:-1])
    ebin = np.digitize(aeta, ENDCAP_ETA) - 1
    keys = []
    for b, s, w, e, a in zip(barrel, st, wheel, ebin, aeta):
        if b:
            keys.append(f"{BARREL_STATION[s]},{w}")
        elif a >= MAX_ABS_ETA or e < 0:
            keys.append("masked")
        else:
            keys.append(f"{s},{ENDCAP_ETA[e]:.1f}-{ENDCAP_ETA[e + 1]:.1f}")
    d["region"] = keys
    d["part"] = np.where(barrel, "barrel", "endcap")
    return d


def keep(args):
    t = json.load(open(args.targets))
    d = odd_regions(args.detectors)
    gid = d.geometry_id.to_numpy(np.uint64)
    hits = np.zeros(len(d))
    n_coll = 0
    for f in sorted(glob.glob(args.library))[: args.library_files or None]:
        z = np.load(f)
        if not np.array_equal(z["geometry_id"], gid):
            raise SystemExit(f"{f}: library converted with a different geometry")
        hits += np.bincount(z["tube"], minlength=len(d))
        n_coll += int(z["n_collisions"])
    rate = hits / n_coll * t["pu"] * HL_LHC_BUNCHES * REV_HZ   # Hz per tube
    d["rate"] = rate
    g = d.groupby(["part", "region"]).agg(rate=("rate", "sum"), area=("area", "sum"), tubes=("rate", "size"))
    g["odd_hz_cm2"] = g.rate / g.area
    tgt = {**{k: v for k, v in t["barrel_station_wheel"].items()}, **t["endcap_station_eta"]}
    g["target_hz_cm2"] = [tgt.get(r, 0.0) for _, r in g.index]
    g["keep"] = np.clip(g.target_hz_cm2 / g.odd_hz_cm2.replace(0, np.nan), 0, 1).fillna(0.0)
    g.loc[g.index.get_level_values("region") == "masked", "keep"] = 0.0
    short = g[(g.target_hz_cm2 > g.odd_hz_cm2) & (g.index.get_level_values("region") != "masked")]
    k = g.keep.to_dict()
    keep_tube = np.array([k[(p, r)] for p, r in zip(d.part, d.region)])
    np.savez(args.output, geometry_id=gid, keep=keep_tube)
    pd.set_option("display.width", 200)
    print(f"{n_coll} library collisions; ODD pileup hit rate vs CMS target per region (PU {t['pu']:.0f}):")
    print(g[["tubes", "odd_hz_cm2", "target_hz_cm2", "keep"]].to_string(float_format=lambda x: f"{x:.3g}"))
    if len(short):
        print(f"WARNING: {len(short)} regions below their CMS target (keep = 1, rate stays low)")
    print(f"wrote {args.output}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="mode", required=True)
    t = sub.add_parser("targets")
    t.add_argument("--zb-dir", required=True, help="directory with ana_cells.json, ana_all.json, muon_geometry_*.csv")
    t.add_argument("--pu", type=float, default=200.0)
    t.add_argument("--output", required=True)
    k = sub.add_parser("keep")
    k.add_argument("--targets", required=True)
    k.add_argument("--detectors", required=True)
    k.add_argument("--library", required=True, help="glob of converted library .npz files")
    k.add_argument("--library-files", type=int, default=0)
    k.add_argument("--output", required=True)
    args = ap.parse_args()
    {"targets": targets, "keep": keep}[args.mode](args)


if __name__ == "__main__":
    sys.exit(main())
