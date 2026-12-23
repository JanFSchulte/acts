#!/usr/bin/env python3
"""Produce the v5 tau3mu signal sample (pileup 0) on a Dask Gateway cluster.

    run_library.py --cluster <name> --jobs 500 --per-job 100 [--first 0] [--out DIR]

Each job runs run_library_job.sh on one worker (one tau3mu_slot each) and
writes <out>/pulib_NNNN.tar.gz; jobs whose output already exists are
skipped, so the production can be resumed.
"""
import argparse
import os
import subprocess
import time

from dask_gateway import Gateway
from distributed import as_completed

JOB = "/work/users/schul105/acts_tau3mu/run_signal_v5_job.sh"


def run(job, n, out, extra=""):
    t0 = time.time()
    p = subprocess.run(["bash", JOB, str(job), str(n), out, extra], capture_output=True, text=True)
    return job, p.returncode, time.time() - t0, p.stdout[-1500:], p.stderr[-1500:]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cluster", required=True)
    ap.add_argument("--jobs", type=int, default=500)
    ap.add_argument("--first", type=int, default=0)
    ap.add_argument("--per-job", type=int, default=100)
    ap.add_argument("--out", default="/depot/cms/users/schul105/tau3mu_signal_v5")
    ap.add_argument("--extra", default="", help="extra arguments for geant4_minbias_benchmark.py")
    args = ap.parse_args()
    client = Gateway().connect(args.cluster).get_client()
    todo = [j for j in range(args.first, args.first + args.jobs)
            if not os.path.exists(f"{args.out}/odd_output_tau3mu_run_{j}.tar.gz")]
    print(f"{len(todo)} jobs to run ({args.jobs - len(todo)} already done)", flush=True)
    futs = [client.submit(run, j, args.per_job, args.out, args.extra, pure=False,
                          resources={"tau3mu_slot": 1}, retries=1) for j in todo]
    n_ok = n_fail = 0
    for f in as_completed(futs):
        try:
            job, rc, dt, out, err = f.result()
        except Exception as e:  # e.g. KilledWorker: the worker ran out of memory
            n_fail += 1
            print(f"[FAIL] {f.key}: {type(e).__name__}: {str(e)[:300]}", flush=True)
            continue
        if rc == 0:
            n_ok += 1
        else:
            n_fail += 1
        print(f"[{'ok' if rc == 0 else 'FAIL'}] job {job} {dt/60:.1f} min | "
              + " | ".join(l.strip() for l in out.splitlines() if l.strip())
              + (f"\n{err}" if rc else ""), flush=True)
    print(f"done: {n_ok} ok, {n_fail} failed")


if __name__ == "__main__":
    main()
