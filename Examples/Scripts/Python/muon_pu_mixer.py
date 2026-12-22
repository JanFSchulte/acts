#!/usr/bin/env python3
"""Pileup mixing and drift-tube digitization for the ODD muon system.

The pileup comes from a library of single minimum-bias collisions simulated
with full Geant4 (QGSP_BERT_HP, tracked to 1 ms, muon-tube hits only; see
purdue_af/geant4_minbias_benchmark.py). Every event, signal or background,
gets its pileup the same way, so the two samples have statistically
identical backgrounds:

  1. Prompt pileup: in every bunch crossing (BX) k that can put a hit into
     the readout window, Poisson(mu) library collisions, shifted by
     k * 25 ns. Only their hits earlier than --slow-split-ns are used.
  2. Slow pileup: library hits later than --slow-split-ns (thermal-neutron
     capture gammas, mostly) are pooled and injected as a Poisson process,
     uniform in time, at the steady-state rate mu * n_slow / 25 ns times the
     bunch filling fraction.
  3. Signal: muon-system hits of the signal vertex (SIGNAL_PV) of a
     production event; Fatras pileup hits in the input are dropped, since
     the library replaces them. Without --signal, events are pure pileup
     (the background sample).
  4. Noise: random hits at the rate measured in CMS ZeroBias data for the
     DT chambers, uniform in time, plus a fixed hot-tube map.

With --calibration, each pileup contribution is kept with a per-tube
probability that brings the pileup hit rate of the tube's region to the CMS
rate (muon_bkg_calibration.py); signal and noise are not affected.

The ODD tubes are digitized like CMS drift tubes: each contribution arrives
at hit time + distance of closest approach to the wire / drift velocity
(by default chosen per tube so the full radius drifts in the CMS DT time,
since the ODD tubes are 1.4-1.9 times wider than CMS DT cells); a
tube records the leading edge and is then dead for --dead-time-ns, after
which a later arrival makes a new digi; digis are kept inside the readout
window and their time is smeared by the TDC resolution.

Output per event, under the production file names so downstream code keeps
working:
  eventN-hits.csv, eventN-particles*.csv   signal truth, unchanged (header
                                           only for background events)
  eventN-measurements.csv                  every digi, ACTS columns (local0
                                           r*phi on the tube wall, local1
                                           along the wire, time c*t in mm)
  eventN-measurement-simhit-map.csv        digis made by signal hits -> rows
                                           of eventN-hits.csv
  eventN-tubedigis.csv                     per digi (same measurement_id):
                                           time and drift radius, true drift
                                           distance, source (0 signal,
                                           1 prompt pileup, 2 slow pileup,
                                           3 noise), BX, PDG, contributions
Pileup simulated hits themselves are not written: at PU200 they are
millions per event.

Library preparation, once per library tarball:

    muon_pu_mixer.py convert --detectors detectors.csv pulib_0000.tar.gz ...

Mixing:

    muon_pu_mixer.py mix --detectors detectors.csv --library 'DIR/*.npz' \\
        [--signal DIR_OR_TAR] --events N --seed S --output OUT

The pileup of an event is seeded with (--seed, event number). Production
jobs reuse event numbers, so give each input file its own --seed (e.g. the
production job index), or the same event numbers get the same pileup.

Times in the ACTS CSV files are c*t in mm (UnitConstants::mm = 1, c = 1);
this script converts with C_MM_PER_NS.
"""
import argparse
import glob
import io
import json
import os
import shutil
import sys
import tarfile
import time

import numpy as np
import pandas as pd

from muon_system_slim import MUON_VOLUMES, SIGNAL_PV

C_MM_PER_NS = 299.792458
BX_NS = 25.0
KEY_COLUMNS = ["particle_id_pv", "particle_id_sv", "particle_id_part",
               "particle_id_gen", "particle_id_subpart"]
# Source codes in tubedigis.csv.
SIGNAL, PROMPT, SLOW, NOISE = 0, 1, 2, 3
# Default noise: CMS DT chambers in ZeroBias, run 384565 (2024G), fit
# rate = a + b * PU; a, the luminosity-independent part, without hot cells.
CMS_DT_NOISE_HZ = 35.1
CMS_DT_HOT_FRACTION = 1.98e-4


class Tubes:
    """The muon-system tubes of detectors.csv: wire frame, radius, length."""

    def __init__(self, path):
        det = pd.read_csv(path, dtype={"geometry_id": np.uint64})
        det = det[det.volume_id.isin(MUON_VOLUMES) & (det.module_id > 0)]
        det = det.sort_values("geometry_id").reset_index(drop=True)
        self.geometry_id = det.geometry_id.to_numpy(np.uint64)
        self.center = det[["cx", "cy", "cz"]].to_numpy(np.float64)
        # local axes in global coordinates: columns of the rotation matrix
        self.u = det[["rot_xu", "rot_yu", "rot_zu"]].to_numpy(np.float64)
        self.v = det[["rot_xv", "rot_yv", "rot_zv"]].to_numpy(np.float64)
        self.w = det[["rot_xw", "rot_yw", "rot_zw"]].to_numpy(np.float64)
        # The ACTS cylinder surface of a tube sits at the mean radius of its
        # gas volume, a DD4hep tubs with rmin = 1 mm (MuonSystem.xml); the
        # drift distance runs up to the gas radius rmax = 2 * r_surface - 1 mm.
        self.surface_radius = det.bound_param0.to_numpy(np.float64)
        self.radius = 2.0 * self.surface_radius - 1.0
        self.half_length = det.bound_param1.to_numpy(np.float64)
        r = np.hypot(self.center[:, 0], self.center[:, 1])
        self.eta = np.arcsinh(self.center[:, 2] / r)
        self.volume = det.volume_id.to_numpy(np.int32)
        self.n = len(det)

    def index(self, geometry_id):
        geometry_id = np.asarray(geometry_id, dtype=np.uint64)
        idx = np.searchsorted(self.geometry_id, geometry_id)
        idx = np.minimum(idx, self.n - 1)
        if not np.all(self.geometry_id[idx] == geometry_id):
            raise ValueError("hits on geometry ids that are not muon tubes")
        return idx

    def local(self, tube, pos, mom):
        """Distance of closest approach to the wire, phi around it and the
        position along it, for straight lines through pos along mom.

        A Fatras hit sits on the tube wall, a Geant4 hit at the midpoint of
        the particle's path through the gas; the line's closest approach
        works for both. It is capped at the hit's own distance from the
        wire (for curling Geant4 electrons) and at the gas radius.
        """
        d = pos - self.center[tube]
        w = self.w[tube]
        z = np.einsum("ij,ij->i", d, w)
        perp = d - z[:, None] * w
        rho = np.linalg.norm(perp, axis=1)
        n = np.cross(w, mom)
        nn = np.linalg.norm(n, axis=1)
        with np.errstate(invalid="ignore", divide="ignore"):
            dca = np.abs(np.einsum("ij,ij->i", d, n)) / nn
        dca = np.where(nn > 1e-12 * np.linalg.norm(mom, axis=1), dca, rho)
        dca = np.minimum(np.minimum(dca, rho), self.radius[tube])
        phi = np.arctan2(np.einsum("ij,ij->i", d, self.v[tube]),
                         np.einsum("ij,ij->i", d, self.u[tube]))
        return dca, phi, z

    def wall_position(self, tube, phi, z):
        """Point on the ACTS surface, where measurements.csv puts them."""
        r = self.surface_radius[tube][:, None]
        return (self.center[tube] + r * np.cos(phi)[:, None] * self.u[tube]
                + r * np.sin(phi)[:, None] * self.v[tube] + z[:, None] * self.w[tube])


def hit_table(tubes, hits, particles=None):
    """Per-hit arrays the digitization needs, from hits.csv (and the
    particle table, for the PDG id)."""
    tube = tubes.index(hits.geometry_id.to_numpy(np.uint64))
    pos = hits[["tx", "ty", "tz"]].to_numpy(np.float64)
    mom = hits[["tpx", "tpy", "tpz"]].to_numpy(np.float64)
    dca, phi, z = tubes.local(tube, pos, mom)
    pdg = np.zeros(len(hits), np.int32)
    if particles is not None and len(hits):
        m = hits[KEY_COLUMNS].merge(particles[KEY_COLUMNS + ["particle_type"]],
                                    on=KEY_COLUMNS, how="left")
        pdg = m.particle_type.fillna(0).to_numpy(np.int32)
    return {
        "tube": tube.astype(np.int32),
        "t": (hits.tt.to_numpy(np.float64) / C_MM_PER_NS).astype(np.float32),
        "dca": dca.astype(np.float32),
        "phi": phi.astype(np.float32),
        "z": z.astype(np.float32),
        "edep": (-hits.deltae.to_numpy(np.float64)).astype(np.float32),
        "pdg": pdg,
    }


# ---------------------------------------------------------------- convert

def convert(tubes, src, dst):
    """One library tarball -> one .npz with per-hit arrays and the
    collision each hit belongs to (0..n_collisions-1 within the file)."""
    hits, parts = {}, {}
    with tarfile.open(src, "r:gz") as tar:
        for m in tar:
            name = os.path.basename(m.name)
            if not m.isfile() or not name.startswith("event"):
                continue
            ev = name.split("-")[0]
            if name.endswith("-hits.csv"):
                hits[ev] = pd.read_csv(tar.extractfile(m), dtype={"geometry_id": np.uint64})
            elif name.endswith("-particles_simulated.csv"):
                parts[ev] = pd.read_csv(tar.extractfile(m))
    cols = {k: [] for k in ("tube", "t", "dca", "phi", "z", "edep", "pdg", "collision")}
    for i, ev in enumerate(sorted(hits)):
        tab = hit_table(tubes, hits[ev], parts.get(ev))
        for k, a in tab.items():
            cols[k].append(a)
        cols["collision"].append(np.full(len(hits[ev]), i, np.int32))
    out = {k: np.concatenate(v) if v else np.zeros(0) for k, v in cols.items()}
    out["n_collisions"] = np.array(len(hits))
    out["geometry_id"] = tubes.geometry_id  # lets mix() check the geometry
    tmp = dst + ".part.npz"
    np.savez(tmp, **out)
    os.replace(tmp, dst)
    return len(hits), len(out["t"])


# -------------------------------------------------------------------- mix

class Library:
    """All library hits in memory, split at slow_split_ns into a prompt part
    sorted by (collision, time) and a pooled slow part."""

    def __init__(self, files, tubes, slow_split_ns, keep_tube):
        prompt = {k: [] for k in ("tube", "t", "dca", "phi", "z", "edep", "pdg", "collision")}
        slow = {k: [] for k in prompt}
        n_coll = 0
        for f in files:
            d = np.load(f)
            if not np.array_equal(d["geometry_id"], tubes.geometry_id):
                raise ValueError(f"{f} was converted with a different geometry")
            keep = keep_tube[d["tube"]]
            is_slow = d["t"] >= slow_split_ns
            for part, sel in ((prompt, keep & ~is_slow), (slow, keep & is_slow)):
                for k in part:
                    a = d[k][sel]
                    part[k].append(a + n_coll if k == "collision" else a)
            n_coll += int(d["n_collisions"])
        self.n_collisions = n_coll
        self.prompt = {k: np.concatenate(v) for k, v in prompt.items()}
        self.slow = {k: np.concatenate(v) for k, v in slow.items()}
        order = np.lexsort((self.prompt["t"], self.prompt["collision"]))
        self.prompt = {k: v[order] for k, v in self.prompt.items()}
        # (collision, time) as one sortable float64 key; times are > -1000 ns
        self.t_offset = 1000.0
        self.t_span = slow_split_ns + 2 * self.t_offset
        self.key = (self.prompt["collision"].astype(np.float64) * self.t_span
                    + self.prompt["t"] + self.t_offset)
        self.slow_per_collision = len(self.slow["t"]) / max(n_coll, 1)

    def ranges(self, collision, t_lo, t_hi):
        """Index ranges of the prompt hits of `collision` with t_lo <= t < t_hi."""
        base = collision.astype(np.float64) * self.t_span + self.t_offset
        lo = np.searchsorted(self.key, base + np.clip(t_lo, -self.t_offset, None))
        hi = np.searchsorted(self.key, base + np.minimum(t_hi, self.t_span - 2 * self.t_offset))
        return lo, np.maximum(hi, lo)


def expand_ranges(lo, hi):
    n = hi - lo
    total = int(n.sum())
    if total == 0:
        return np.zeros(0, np.int64), np.zeros(0, np.int64)
    which = np.repeat(np.arange(len(lo)), n)
    start = np.cumsum(n) - n
    return lo[which] + (np.arange(total) - start[which]), which


class Mixer:
    def __init__(self, args, tubes, library):
        self.a = args
        self.tubes = tubes
        self.lib = library
        # mm/ns per tube: CMS DT timing (full drift in --max-drift-ns), or a
        # fixed velocity, under which the large ODD tubes drift for longer
        if args.drift_velocity_um_per_ns:
            self.v_tube = np.full(tubes.n, args.drift_velocity_um_per_ns * 1e-3)
        else:
            self.v_tube = tubes.radius / args.max_drift_ns
        self.max_drift = float((tubes.radius / self.v_tube).max())
        self.dead = args.dead_time_ns if args.dead_time_ns is not None else self.max_drift
        # arrivals that can matter: inside the window, or just before it,
        # keeping the tube dead into the window
        self.arr_lo = args.window_ns[0] - self.dead
        self.arr_hi = args.window_ns[1]
        # BXs whose prompt hits (t < slow split) can arrive in [arr_lo, arr_hi]
        self.k_min = int(np.floor((self.arr_lo - self.max_drift - args.slow_split_ns) / BX_NS))
        self.k_max = int(np.ceil(self.arr_hi / BX_NS))
        self.keep_tube = tube_mask(args, tubes)
        self.noise_rate = noise_rates(args, tubes, self.keep_tube)   # Hz per tube
        # per-tube probability to keep a pileup contribution
        # (muon_bkg_calibration.py keep), 1 without calibration
        self.pu_keep = np.ones(tubes.n)
        if args.calibration:
            c = np.load(args.calibration)
            if not np.array_equal(c["geometry_id"], tubes.geometry_id):
                raise ValueError(f"{args.calibration} was made for a different geometry")
            self.pu_keep = c["keep"].astype(np.float64)

    # contributions: dict of arrays tube, arrival, dca, phi, z, edep, pdg,
    # source, bx, hit_row (row in the signal hits.csv, -1 otherwise)

    def pileup(self, rng):
        lib, a = self.lib, self.a
        ks = np.arange(self.k_min, self.k_max + 1)
        n = rng.poisson(a.pu, len(ks))
        k = np.repeat(ks, n)
        coll = rng.integers(0, lib.n_collisions, len(k))
        # library times that can arrive in [arr_lo, arr_hi] from BX k
        lo, hi = lib.ranges(coll, self.arr_lo - self.max_drift - BX_NS * k,
                            self.arr_hi - BX_NS * k)
        idx, which = expand_ranges(lo, hi)
        p = {key: lib.prompt[key][idx] for key in ("tube", "t", "dca", "phi", "z", "edep", "pdg")}
        p["t"] = p["t"] + BX_NS * k[which]
        p["source"] = np.full(len(idx), PROMPT, np.int8)
        p["bx"] = k[which].astype(np.int32)
        # slow: steady-state Poisson process over the arrival range
        span = self.arr_hi - (self.arr_lo - self.max_drift)
        rate = a.pu * a.filling_fraction * lib.slow_per_collision / BX_NS
        ns = rng.poisson(rate * span) if len(lib.slow["t"]) else 0
        sidx = rng.integers(0, max(len(lib.slow["t"]), 1), ns)
        s = {key: lib.slow[key][sidx] for key in ("tube", "dca", "phi", "z", "edep", "pdg")}
        s["t"] = rng.uniform(self.arr_lo - self.max_drift, self.arr_hi, ns).astype(np.float32)
        s["source"] = np.full(ns, SLOW, np.int8)
        s["bx"] = np.full(ns, np.iinfo(np.int32).min, np.int32)
        return [p, s], n

    def noise(self, rng):
        lam = self.noise_rate * 1e-9 * (self.arr_hi - self.arr_lo)
        n = rng.poisson(lam.sum())
        tube = rng.choice(self.tubes.n, n, p=lam / lam.sum()) if n else np.zeros(0, np.int64)
        r = self.tubes.radius[tube]
        return {
            "tube": tube.astype(np.int32),
            # noise is a leading edge at a random time, no drift
            "arrival": rng.uniform(self.arr_lo, self.arr_hi, n),
            "dca": np.full(n, np.nan, np.float32),
            "phi": rng.uniform(-np.pi, np.pi, n).astype(np.float32),
            "z": (rng.uniform(-1, 1, n) * self.tubes.half_length[tube]).astype(np.float32),
            "edep": np.zeros(n, np.float32),
            "pdg": np.zeros(n, np.int32),
            "source": np.full(n, NOISE, np.int8),
            "bx": np.full(n, np.iinfo(np.int32).min, np.int32),
            "hit_row": np.full(n, -1, np.int64),
        } if n else None

    def digitize(self, parts, rng):
        a = self.a
        c = {}
        for key in ("tube", "dca", "phi", "z", "edep", "pdg", "source", "bx", "hit_row"):
            c[key] = np.concatenate([p[key] for p in parts])
        c["arrival"] = np.concatenate([p["arrival"] for p in parts]).astype(np.float64)
        # efficiency and threshold act on each contribution, the background
        # calibration on pileup contributions; noise is kept
        pileup = (c["source"] == PROMPT) | (c["source"] == SLOW)
        keep = self.keep_tube[c["tube"]] & (
            (c["source"] == NOISE)
            | ((rng.random(len(c["tube"])) < a.efficiency) & (c["edep"] >= a.edep_threshold_kev * 1e-6)
               & (~pileup | (rng.random(len(c["tube"])) < self.pu_keep[c["tube"]]))))
        keep &= (c["arrival"] >= self.arr_lo) & (c["arrival"] < self.arr_hi)
        c = {k: v[keep] for k, v in c.items()}
        order = np.lexsort((c["arrival"], c["tube"]))
        c = {k: v[order] for k, v in c.items()}
        # leading edge per tube, dead time, repeat on what arrives later
        digi_of = np.full(len(c["tube"]), -1, np.int64)
        lead = []
        remaining = np.arange(len(c["tube"]))
        while len(remaining):
            tube = c["tube"][remaining]
            first = np.ones(len(remaining), bool)
            first[1:] = tube[1:] != tube[:-1]
            starts = remaining[first]
            t0 = np.repeat(c["arrival"][starts], np.diff(np.append(np.flatnonzero(first), len(remaining))))
            covered = c["arrival"][remaining] < t0 + self.dead
            digi_of[remaining[covered]] = len(lead) + np.cumsum(first)[covered] - 1
            lead.extend(starts.tolist())
            remaining = remaining[~covered]
        lead = np.array(lead, np.int64)
        t_meas = c["arrival"][lead] + rng.normal(0.0, a.tdc_sigma_ns, len(lead))
        inwin = (t_meas >= a.window_ns[0]) & (t_meas < a.window_ns[1])
        new_id = np.full(len(lead), -1, np.int64)
        new_id[inwin] = np.arange(inwin.sum())
        n_contrib = np.bincount(digi_of, minlength=len(lead))
        return c, lead[inwin], t_meas[inwin], n_contrib[inwin], new_id[digi_of]

    def event(self, rng, signal):
        parts, n_coll = self.pileup(rng)
        for p in parts:
            p["arrival"] = p["t"].astype(np.float64) + p["dca"] / self.v_tube[p["tube"]]
            p["hit_row"] = np.full(len(p["t"]), -1, np.int64)
        if signal is not None:
            s = dict(signal)
            s["arrival"] = s["t"].astype(np.float64) + s["dca"] / self.v_tube[s["tube"]]
            parts.append(s)
        nz = self.noise(rng)
        if nz is not None:
            parts.append(nz)
        c, lead, t_meas, n_contrib, digi_of = self.digitize(parts, rng)
        return c, lead, t_meas, n_contrib, digi_of, int(n_coll.sum())


def tube_mask(args, tubes):
    keep = np.ones(tubes.n, bool)
    if args.max_abs_eta is not None:
        keep &= np.abs(tubes.eta) <= args.max_abs_eta
    return keep


def noise_rates(args, tubes, keep):
    """Noise rate per tube in Hz: a flat rate (optionally scaled with tube
    length to the 234.8 cm CMS DT cells), plus hot tubes drawn once per
    --noise-seed, i.e. the same hot tubes in every event of a sample."""
    rate = np.full(tubes.n, args.noise_hz, np.float64)
    if args.noise_scale_length:
        rate *= 2 * tubes.half_length / 2348.0
    targets = json.load(open(args.noise_targets)) if args.noise_targets else None
    if targets and args.hot_fraction > 0:
        hot_rates = np.array(targets["DT"]["hot_channel_rates_hz_at_pu61"], np.float64)
        rng = np.random.default_rng(args.noise_seed)
        n_hot = rng.poisson(args.hot_fraction * tubes.n)
        hot = rng.choice(tubes.n, n_hot, replace=False)
        rate[hot] += rng.choice(hot_rates, n_hot)
    return np.where(keep, rate, 0.0)


# ------------------------------------------------------------------ input

def read_signal_events(path):
    """{event name: {suffix: text}} from a production directory or tarball."""
    events = {}
    detectors = None

    def add(name, text):
        nonlocal detectors
        base = os.path.basename(name)
        if base == "detectors.csv":
            detectors = text
        elif base.startswith("event") and base.endswith(".csv"):
            ev, suffix = base.split("-", 1)
            events.setdefault(ev, {})[suffix] = text

    if os.path.isdir(path):
        for name in sorted(os.listdir(path)):
            with open(os.path.join(path, name)) as fh:
                add(name, fh.read())
    else:
        with tarfile.open(path) as tar:
            for m in tar:
                if m.isfile() and m.name.endswith(".csv"):
                    add(m.name, tar.extractfile(m).read().decode())
    return events, detectors


def signal_hits(tubes, files):
    """Muon-system hits of the signal vertex, with their hits.csv rows."""
    hits = pd.read_csv(io.StringIO(files["hits.csv"]), dtype={"geometry_id": np.uint64})
    parts = None
    if "particles_simulated.csv" in files:
        parts = pd.read_csv(io.StringIO(files["particles_simulated.csv"]))
    vol = (hits.geometry_id.to_numpy(np.uint64) >> np.uint64(56)).astype(int)
    rows = np.flatnonzero(np.isin(vol, list(MUON_VOLUMES)) & (hits.particle_id_pv.to_numpy() == SIGNAL_PV))
    tab = hit_table(tubes, hits.iloc[rows], parts)
    tab["source"] = np.full(len(rows), SIGNAL, np.int8)
    tab["bx"] = np.zeros(len(rows), np.int32)
    tab["hit_row"] = rows.astype(np.int64)
    return tab


def signal_only(text, keep_rows=None):
    """hits.csv restricted to the signal vertex (keeps the original lines);
    returns the text and {old row: new row}."""
    lines = text.splitlines(keepends=True)
    out, rows = [lines[0]], {}
    for i, line in enumerate(lines[1:]):
        if int(line.split(",", 1)[0]) == SIGNAL_PV:
            rows[i] = len(out) - 1
            out.append(line)
    return "".join(out), rows


# ----------------------------------------------------------------- output

MEAS_HEADER = ("measurement_id,geometry_id,local_key,local0,local1,phi,theta,time,"
               "var_local0,var_local1,var_phi,var_theta,var_time,global_x,global_y,global_z\n")
DIGI_HEADER = ("measurement_id,geometry_id,time_ns,drift_radius_mm,true_dca_mm,source,bx,"
               "pdg,edep_kev,n_contributions\n")


def write_event(out, ev, mixer, rng, c, lead, t_meas, n_contrib, digi_of, row_map):
    tubes, a = mixer.tubes, mixer.a
    tube = c["tube"][lead]
    phi = c["phi"][lead].astype(np.float64)
    z = c["z"][lead].astype(np.float64)
    # same smearing as the muon entries of odd-muon-digi-smearing-config.json
    phi_s = phi + np.clip(rng.normal(0, 1, len(lead)), -3, 3) * 0.1 / tubes.surface_radius[tube]
    z_s = z + np.clip(rng.normal(0, 1, len(lead)), -3, 3) * 10.0
    g = tubes.wall_position(tube, phi_s, z_s)
    gid = tubes.geometry_id[tube]
    drift_r = np.clip(t_meas * mixer.v_tube[tube], 0.0, tubes.radius[tube])
    m = pd.DataFrame({
        "measurement_id": np.arange(len(lead)), "geometry_id": gid, "local_key": "",
        "local0": tubes.surface_radius[tube] * phi_s, "local1": z_s, "phi": 0, "theta": 0,
        "time": t_meas * C_MM_PER_NS, "var_local0": 0.01, "var_local1": 100.0,
        "var_phi": 0, "var_theta": 0, "var_time": (a.tdc_sigma_ns * C_MM_PER_NS) ** 2,
        "global_x": g[:, 0], "global_y": g[:, 1], "global_z": g[:, 2]})
    m.to_csv(os.path.join(out, f"{ev}-measurements.csv"), index=False, float_format="%.9g")
    bx = c["bx"][lead].astype(np.float64)
    bx[bx == np.iinfo(np.int32).min] = np.nan
    d = pd.DataFrame({
        "measurement_id": np.arange(len(lead)), "geometry_id": gid,
        "time_ns": t_meas, "drift_radius_mm": drift_r, "true_dca_mm": c["dca"][lead],
        "source": c["source"][lead], "bx": pd.array(bx, dtype="Int32"), "pdg": c["pdg"][lead],
        "edep_kev": c["edep"][lead] * 1e6, "n_contributions": n_contrib})
    d.to_csv(os.path.join(out, f"{ev}-tubedigis.csv"), index=False, float_format="%.6g")
    # every signal hit that went into a digi
    sig = (c["source"] == SIGNAL) & (digi_of >= 0)
    pairs = sorted(zip(digi_of[sig].tolist(), [row_map[r] for r in c["hit_row"][sig].tolist()]))
    with open(os.path.join(out, f"{ev}-measurement-simhit-map.csv"), "w") as fh:
        fh.write("measurement_id,hit_id\n")
        fh.writelines(f"{mm},{h}\n" for mm, h in pairs)
    return np.bincount(c["source"][lead], minlength=4)


def mix(args):
    t0 = time.time()
    tubes = Tubes(args.detectors)
    files = sorted(glob.glob(args.library))[: args.library_files or None]
    if not files:
        raise SystemExit(f"no library files match {args.library}")
    keep = tube_mask(args, tubes)
    lib = Library(files, tubes, args.slow_split_ns, keep)
    mixer = Mixer(args, tubes, lib)
    print(f"muon_pu_mixer: {lib.n_collisions} library collisions from {len(files)} files, "
          f"{len(lib.prompt['t'])} prompt + {len(lib.slow['t'])} slow hits; BX {mixer.k_min}..{mixer.k_max}, "
          f"window {args.window_ns} ns, dead time {mixer.dead:.0f} ns, "
          f"{keep.sum()}/{tubes.n} tubes; loaded in {time.time() - t0:.0f} s", flush=True)
    os.makedirs(args.output, exist_ok=True)
    signal_events, detectors_text = read_signal_events(args.signal) if args.signal else ({}, None)
    if args.signal:
        names = sorted(signal_events)[: args.events or None]
    else:
        names = [f"event{i:09d}" for i in range(args.skip, args.skip + args.events)]
    if detectors_text is not None:
        with open(os.path.join(args.output, "detectors.csv"), "w") as fh:
            fh.write(detectors_text)
    else:
        shutil.copyfile(args.detectors, os.path.join(args.output, "detectors.csv"))
    totals = np.zeros(4, np.int64)
    for ev in names:
        rng = np.random.default_rng([args.seed, int(ev[5:])])
        te = time.time()
        sig, row_map = None, {}
        if args.signal:
            f = signal_events[ev]
            sig = signal_hits(tubes, f)
            hits_text, row_map = signal_only(f["hits.csv"])
            sig["hit_row"] = np.array([row_map[r] for r in sig["hit_row"].tolist()], np.int64)
            row_map = {r: r for r in row_map.values()}
            with open(os.path.join(args.output, f"{ev}-hits.csv"), "w") as fh:
                fh.write(hits_text)
            for suffix in ("particles.csv", "particles_simulated.csv"):
                if suffix in f:
                    with open(os.path.join(args.output, f"{ev}-{suffix}"), "w") as fh:
                        fh.write(f[suffix])
        else:
            for suffix, header in (("hits.csv", "particle_id_pv,particle_id_sv,particle_id_part,"
                                    "particle_id_gen,particle_id_subpart,geometry_id,tx,ty,tz,tt,"
                                    "tpx,tpy,tpz,te,deltapx,deltapy,deltapz,deltae,index\n"),
                                   ("particles.csv", ",".join(KEY_COLUMNS) + ",particle_type,process,"
                                    "vx,vy,vz,vt,px,py,pz,m,q\n")):
                with open(os.path.join(args.output, f"{ev}-{suffix}"), "w") as fh:
                    fh.write(header)
            shutil.copyfile(os.path.join(args.output, f"{ev}-particles.csv"),
                            os.path.join(args.output, f"{ev}-particles_simulated.csv"))
        c, lead, t_meas, n_contrib, digi_of, n_coll = mixer.event(rng, sig)
        counts = write_event(args.output, ev, mixer, rng, c, lead, t_meas, n_contrib, digi_of, row_map)
        totals += counts
        print(f"{ev}: {n_coll} collisions, {len(c['tube'])} contributions -> {len(lead)} digis "
              f"(signal {counts[0]}, prompt PU {counts[1]}, slow PU {counts[2]}, noise {counts[3]}) "
              f"in {time.time() - te:.1f} s", flush=True)
    print(f"muon_pu_mixer: {len(names)} events in {time.time() - t0:.0f} s; digis per event: "
          f"signal {totals[0] / max(len(names), 1):.1f}, prompt PU {totals[1] / max(len(names), 1):.0f}, "
          f"slow PU {totals[2] / max(len(names), 1):.0f}, noise {totals[3] / max(len(names), 1):.1f}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="mode", required=True)
    c = sub.add_parser("convert", help="library tarballs -> .npz next to them")
    c.add_argument("--detectors", required=True)
    c.add_argument("--output-dir", help="default: next to each tarball")
    c.add_argument("tarballs", nargs="+")
    m = sub.add_parser("mix", help="mix pileup into events and digitize")
    m.add_argument("--detectors", required=True, help="detectors.csv of the production geometry")
    m.add_argument("--library", required=True, help="glob of converted library .npz files")
    m.add_argument("--library-files", type=int, default=0, help="use only the first N files")
    m.add_argument("--signal", help="production output directory or tarball; omit for pure pileup")
    m.add_argument("--events", type=int, default=0, help="events to make (all signal events if 0)")
    m.add_argument("--skip", type=int, default=0, help="first event number for pure pileup")
    m.add_argument("--seed", type=int, default=1)
    m.add_argument("--output", required=True)
    m.add_argument("--pu", type=float, default=200.0, help="mean collisions per BX")
    m.add_argument("--filling-fraction", type=float, default=2760 / 3564,
                   help="filled bunch fraction, scales the slow pileup (HL-LHC 2760/3564)")
    m.add_argument("--slow-split-ns", type=float, default=500.0,
                   help="library hits after this are pooled as the slow component")
    m.add_argument("--window-ns", type=float, nargs=2, default=[-50.0, 450.0],
                   help="readout window of the digi time, relative to the triggered BX")
    m.add_argument("--max-drift-ns", type=float, default=380.0,
                   help="drift time over the full gas radius (CMS DT: about 380 ns)")
    m.add_argument("--drift-velocity-um-per-ns", type=float, default=None,
                   help="fixed drift velocity instead of --max-drift-ns (CMS DT gas: 54.6)")
    m.add_argument("--dead-time-ns", type=float, default=None,
                   help="per tube after a leading edge (default: maximum drift time)")
    m.add_argument("--tdc-sigma-ns", type=float, default=3.0)
    m.add_argument("--efficiency", type=float, default=0.98, help="per contribution")
    m.add_argument("--edep-threshold-kev", type=float, default=0.0)
    m.add_argument("--max-abs-eta", type=float, default=None,
                   help="mask tubes beyond this |eta| (CMS coverage: 2.8)")
    m.add_argument("--calibration", help="per-tube pileup keep fractions from muon_bkg_calibration.py keep")
    m.add_argument("--noise-hz", type=float, default=CMS_DT_NOISE_HZ, help="per tube")
    m.add_argument("--noise-scale-length", action="store_true",
                   help="scale --noise-hz with tube length relative to the 234.8 cm CMS DT cell")
    m.add_argument("--noise-targets", help="cms_muon_noise_background_targets.json, for hot-tube rates")
    m.add_argument("--hot-fraction", type=float, default=CMS_DT_HOT_FRACTION)
    m.add_argument("--noise-seed", type=int, default=12345, help="fixes the hot-tube map")
    args = ap.parse_args()
    if args.mode == "convert":
        tubes = Tubes(args.detectors)
        for src in args.tarballs:
            base = os.path.basename(src).replace(".tar.gz", ".npz")
            dst = os.path.join(args.output_dir or os.path.dirname(src), base)
            t = time.time()
            n, nh = convert(tubes, src, dst)
            print(f"{src} -> {dst}: {n} collisions, {nh} hits, {time.time() - t:.0f} s", flush=True)
    else:
        mix(args)


if __name__ == "__main__":
    sys.exit(main())
