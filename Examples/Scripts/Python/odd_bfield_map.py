#!/usr/bin/env python3
"""Magnetic field map of the ODD solenoid with its iron (r-z, axisymmetric).

Solves magnetostatics for the flux function psi = r * A_phi,

    d/dr(nu/r dpsi/dr) + d/dz(nu/r dpsi/dz) = -J_phi,
    B_z = (1/r) dpsi/dr,  B_r = -(1/r) dpsi/dz,  nu = 1 / (mu0 mu_r(|B|)),

by finite differences on a uniform grid, with psi = 0 on the axis and on the
outer boundary. Sources and materials, from the ODD XML constants:

  - the solenoid coil (sol_rmin..sol_rmax, |z| < sol_hlength), its current
    scaled so that B_z = --b-center at the origin;
  - magnetic steel (Steel235): the muon return yoke rings and discs, the
    endcap absorber, HF absorber and collar, YE4 wall and forward shielding
    (ODDShielding), and
    the HCal, whose absorber is steel too (homogenised: 3 cm steel per
    5.1 cm layer, flux along the layers, mu_eff = f * mu_r + (1 - f));
  - steel saturation: mu_r(|B|) from a low-carbon-steel B-H curve, iterated.

Writes the map in the text format of acts.MagneticFieldMapRz (r z Br Bz per
line, mm and T, full z range: a first-quadrant map would be mirrored without
flipping the sign of B_r).

    odd_bfield_map.py --odd-xml <odd>/xml --output odd-bfield-map.txt

The generation scripts load it with odd_field() (data/odd-bfield-map.txt of
the ODD checkout); --bfield constant gives back the old uniform 2 T.
"""
import argparse
import math
import re

import pathlib

import numpy as np

MU0 = 4e-7 * math.pi
# Low-carbon steel B-H curve (B in T, H in A/m), typical of 1010 steel.
BH_B = np.array([0.0, 0.2, 0.5, 0.8, 1.0, 1.2, 1.4, 1.5, 1.6, 1.7, 1.8, 1.9, 2.0, 2.1, 2.2, 2.4])
BH_H = np.array([0.0, 60.0, 110.0, 160.0, 210.0, 300.0, 500.0, 800.0, 1500.0, 3000.0,
                 6000.0, 11000.0, 20000.0, 40000.0, 80000.0, 240000.0])
HCAL_STEEL_FRACTION = 3.0 / 5.1


def odd_field(odd_dir, kind="map"):
    """The magnetic field for ODD simulation: this script's map (default) or
    the uniform 2 T used before the map existed."""
    import acts

    u = acts.UnitConstants
    if kind == "constant":
        return acts.ConstantBField(acts.Vector3(0.0, 0.0, 2.0 * u.T))
    path = pathlib.Path(odd_dir) / "data" / "odd-bfield-map.txt"
    if not path.exists():
        raise FileNotFoundError(f"{path} missing; make it with odd_bfield_map.py")
    return acts.MagneticFieldMapRz(str(path), lengthUnit=u.mm, BFieldUnit=u.T)


def read_constants(xml_dir):
    """Constants of OpenDataDetectorEnvelopes.xml, in mm."""
    text = open(f"{xml_dir}/OpenDataDetectorEnvelopes.xml").read()
    env = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "deg": 1.0}
    for name, value in re.findall(r'<constant\s+name="(\w+)"\s+value="([^"]+)"', text):
        try:
            env[name] = float(eval(value.replace("*", " * "), {}, env))
        except Exception:
            pass
    return env


def regions(c):
    """(name, rmin, rmax, zmin, zmax, kind) in m, z >= 0 half; mirrored."""
    m = 1e-3
    out = [("coil", c["sol_rmin"], c["sol_rmax"], 0.0, c["sol_hlength"], "coil"),
           ("HCal barrel", c["hcal_b_rmin"], c["hcal_b_rmax"], 0.0, c["hcal_b_hlength"], "hcal"),
           ("HCal endcap", c["hcal_e_inner_radius"], c["hcal_e_outer_radius"],
            c["hcal_e_min_z"], c["hcal_e_max_z"], "hcal"),
           ("yoke barrel 1", c["ms_yoke_b1_rmin"], c["ms_yoke_b1_rmax"], 0.0, c["ms_yoke_b_dz"], "steel"),
           ("yoke barrel 2", c["ms_yoke_b2_rmin"], c["ms_yoke_b2_rmax"], 0.0, c["ms_yoke_b_dz"], "steel"),
           ("endcap absorber", c["sh_absorber_rmin"], c["sh_absorber_rmax"],
            c["sh_absorber_zmin"], c["sh_absorber_zmax"], "steel"),
           ("HF absorber", c["sh_hf_rmin"], c["sh_hf_rmax"], c["sh_hf_zmin"], c["sh_hf_zmax"], "steel"),
           ("YE4 wall", c["sh_ye4_rmin"], c["sh_back_rmax"], c["sh_ye4_zmin"], c["sh_ye4_zmax"], "steel"),
           ("HF collar", c["sh_collar_rmin"], c["sh_collar_rmax"], c["sh_ye4_zmax"], c["sh_hf_zmin"], "steel"),
           ("forward shielding", c["sh_fwd_rmin"], c["sh_fwd_rmax"], c["sh_fwd_zmin"], c["sh_fwd_zmax"], "steel")]
    for i in (1, 2, 3):
        zc, dz = c["ms_e_z"] + c[f"ms_yoke_e{i}_z"], c[f"ms_yoke_e{i}_dz"]
        out.append((f"yoke endcap {i}", c[f"ms_yoke_e{i}_rmin"], c["ms_yoke_e_rmax"], zc - dz, zc + dz, "steel"))
    return [(n, a * m, b * m, z0 * m, z1 * m, k) for n, a, b, z0, z1, k in out]


def mu_r_steel(b):
    b = np.clip(b, 1e-4, BH_B[-1])
    return b / (MU0 * np.interp(b, BH_B, BH_H) + 1e-30)


def solve(c, h, r_max, z_max, b_center, iterations, log):
    import scipy.sparse as sp
    import scipy.sparse.linalg as spla

    nr, nz = int(round(r_max / h)), int(round(z_max / h))
    r = np.arange(nr + 1) * h
    z = np.arange(-nz, nz + 1) * h
    # cell centres (between nodes), for materials
    rc = 0.5 * (r[1:] + r[:-1])
    zc = 0.5 * (z[1:] + z[:-1])
    RC, ZC = np.meshgrid(rc, np.abs(zc), indexing="ij")
    kind = np.zeros(RC.shape, np.int8)       # 0 air, 1 steel, 2 HCal mix
    coil = np.zeros(RC.shape, bool)
    for name, a, b, z0, z1, k in regions(c):
        sel = (RC >= a) & (RC < b) & (ZC >= z0) & (ZC < z1)
        if k == "coil":
            coil |= sel
        else:
            kind[sel] = 1 if k == "steel" else 2
    mu = np.ones(RC.shape)
    mu[kind > 0] = 1000.0
    # unknowns: interior nodes i = 1..nr-1, j = 1..2nz-1
    ni, nj = nr - 1, 2 * nz - 1
    idx = lambda i, j: (i - 1) * nj + (j - 1)
    current = 1.0
    b_prev = None
    for it in range(iterations):
        mu_eff = np.where(kind == 2, HCAL_STEEL_FRACTION * mu + (1 - HCAL_STEEL_FRACTION), mu)
        nu = 1.0 / (MU0 * mu_eff)               # per cell
        a = nu / RC                             # coefficient nu / r per cell
        # face coefficients: r-faces between nodes (i, j) and (i+1, j) use the
        # two cells above/below in z; z-faces use the two cells left/right in r
        ar = np.zeros((nr, 2 * nz + 1))
        ar[:, 1:-1] = 0.5 * (a[:, 1:] + a[:, :-1])
        az = np.zeros((nr + 1, 2 * nz))
        az[1:-1, :] = 0.5 * (a[1:, :] + a[:-1, :])
        I, J = np.meshgrid(np.arange(1, nr), np.arange(1, 2 * nz), indexing="ij")
        I, J = I.ravel(), J.ravel()
        cE, cW = ar[I, J], ar[I - 1, J]
        cN, cS = az[I, J], az[I, J - 1]
        rows, cols, vals = [idx(I, J)], [idx(I, J)], [-(cE + cW + cN + cS)]
        for di, dj, cf in ((1, 0, cE), (-1, 0, cW), (0, 1, cN), (0, -1, cS)):
            ii, jj = I + di, J + dj
            ok = (ii >= 1) & (ii <= nr - 1) & (jj >= 1) & (jj <= 2 * nz - 1)
            rows.append(idx(I, J)[ok]); cols.append(idx(ii[ok], jj[ok])); vals.append(cf[ok])
        A = sp.csr_matrix((np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols))),
                          shape=(ni * nj, ni * nj))
        # node current density: average of the four surrounding cells
        jc = coil.astype(float)
        jn = 0.25 * (jc[1:, 1:] + jc[1:, :-1] + jc[:-1, 1:] + jc[:-1, :-1])
        rhs = -current * jn.ravel() * h * h
        psi = np.zeros((nr + 1, 2 * nz + 1))
        psi[1:-1, 1:-1] = spla.spsolve(A.tocsc(), rhs).reshape(ni, nj)
        br, bz = fields(psi, r, h)
        b0 = bz[0, nz]
        current *= b_center / b0
        br *= b_center / b0
        bz *= b_center / b0
        # |B| per cell for the steel permeability
        bmag = np.hypot(br, bz)
        bcell = 0.25 * (bmag[1:, 1:] + bmag[1:, :-1] + bmag[:-1, 1:] + bmag[:-1, :-1])
        # in the HCal mix the flux runs in the steel layers
        bsteel = np.where(kind == 2, bcell / HCAL_STEEL_FRACTION, bcell)
        new_mu = np.where(kind > 0, mu_r_steel(bsteel), 1.0)
        change = np.inf if b_prev is None else np.max(np.abs(bmag - b_prev))
        b_prev = bmag
        log(f"iteration {it}: max |B| in steel {bsteel[kind > 0].max():.2f} T, "
            f"max field change {change:.2e} T")
        if change < 1e-3:
            break
        # damped in log(mu): the few cells near saturation otherwise oscillate
        mu = np.where(kind > 0, np.exp(0.7 * np.log(mu) + 0.3 * np.log(new_mu)), 1.0)
    return r, z, br, bz, kind


def fields(psi, r, h):
    """B_r, B_z at the nodes from psi (central differences; axis limit)."""
    dpsi_dr = np.gradient(psi, h, axis=0)
    dpsi_dz = np.gradient(psi, h, axis=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        bz = dpsi_dr / r[:, None]
        br = -dpsi_dz / r[:, None]
    # on the axis psi ~ Bz r^2 / 2
    bz[0] = 2.0 * psi[1] / h ** 2
    br[0] = 0.0
    return br, bz


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--odd-xml", required=True, help="the ODD xml directory")
    ap.add_argument("--output", required=True)
    ap.add_argument("--b-center", type=float, default=2.0, help="B_z at the origin in T (ODD: 2 T)")
    ap.add_argument("--step-m", type=float, default=0.05)
    ap.add_argument("--r-max-m", type=float, default=16.0)
    ap.add_argument("--z-max-m", type=float, default=30.0)
    ap.add_argument("--iterations", type=int, default=30)
    args = ap.parse_args()
    c = read_constants(args.odd_xml)
    r, z, br, bz, kind = solve(c, args.step_m, args.r_max_m, args.z_max_m, args.b_center,
                               args.iterations, lambda s: print(s, flush=True))
    nz = (len(z) - 1) // 2

    def at(rm, zm):
        i, j = int(round(rm / args.step_m)), nz + int(round(zm / args.step_m))
        return f"Br {br[i, j]:+.3f} Bz {bz[i, j]:+.3f} T"

    for label, rm, zm in [("origin", 0, 0), ("tracker r=1 m", 1.0, 0), ("coil end z=3 m", 0.5, 3.0),
                          ("HCal r=2.5 m", 2.5, 0), ("muon station 1 r=4 m", 4.0, 0),
                          ("yoke ring 1 r=4.95 m", 4.95, 0), ("station 2 r=5.8 m", 5.8, 0),
                          ("yoke ring 2 r=6.7 m", 6.7, 0), ("station 3 r=7.6 m", 7.6, 0),
                          ("endcap station 1 z=7.6 m r=2.5 m", 2.5, 7.6),
                          ("endcap yoke 1 z=8.3 m r=2.5 m", 2.5, 8.3)]:
        print(f"{label:38s} {at(rm, zm)}")
    # acts' reader indexes node (i_r, i_z) as i_z * n_r + i_r: r runs fastest
    R, Z = np.meshgrid(r * 1e3, z * 1e3, indexing="ij")
    np.savetxt(args.output, np.column_stack([R.T.ravel(), Z.T.ravel(), br.T.ravel(), bz.T.ravel()]),
               fmt=["%.1f", "%.1f", "%.6g", "%.6g"])
    print(f"wrote {args.output}: {len(r)} x {len(z)} nodes")


if __name__ == "__main__":
    main()
