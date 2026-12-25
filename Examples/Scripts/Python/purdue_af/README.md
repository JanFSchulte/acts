# Building and running tau3mu production on the Purdue Analysis Facility

Step-by-step recipe for building this ACTS checkout and running
[`full_chain_odd_tau3mu.py`](../full_chain_odd_tau3mu.py) on a [Purdue
Analysis Facility](https://analysis-facility.physics.purdue.edu) session,
either locally or fanned out across a Dask Gateway cluster instead of
SLURM (see [`../acts_tau3mu_submit.sh`](../acts_tau3mu_submit.sh) /
[`../submitSLURM.py`](../submitSLURM.py) for the SLURM version this ports).

Run every command below from a terminal in your AF session (JupyterLab's
Terminal app, or the VS Code terminal).

## 1. Get the code

Clone under `/work`, not `/home` -- `/home` isn't visible to the
Dask/Kubernetes workers used in the production step further down.

```console
$ mkdir -p /work/users/$USER
$ cd /work/users/$USER
$ git clone --branch tau3mu_muon_system https://github.com/JanFSchulte/acts acts_tau3mu
$ cd acts_tau3mu
$ git submodule update --init --recursive
```

Everything from here on assumes your current directory is this checkout,
i.e. `/work/users/$USER/acts_tau3mu`.

To update an existing checkout, pull, update the ODD submodule (the
detector geometry: XML *and* the C++ DD4hep plugin that builds it) and
rebuild (section 3; also `WITH_GEANT4=1` if you use the Geant4 build):

```console
$ git pull
$ git submodule update --init --recursive
$ Examples/Scripts/Python/purdue_af/build.sh
```

Skipping the rebuild leaves new geometry XML with an old plugin library;
DD4hep then stops with e.g. `No factory with name create(oddshielding) for
type oddshielding is found`. `grep ODDShielding
build/thirdparty/OpenDataDetector/factory/libOpenDataDetector.components`
shows whether the plugin is current.

## 2. One-time environment setup

```console
$ cd /work/users/$USER/acts_tau3mu
$ Examples/Scripts/Python/purdue_af/setup_env.sh
```

This creates two pixi environments under `.purdue-af/` (`gccenv`, used
only to build; `daskenv`, used only to run a Dask production campaign).
Takes a couple of minutes. Safe to re-run.

## 3. Build

```console
$ cd /work/users/$USER/acts_tau3mu
$ Examples/Scripts/Python/purdue_af/build.sh
```

Takes 15-60 minutes depending on cache state. Uses all available cores by
default; set `BUILD_JOBS=N` to limit it, e.g. `BUILD_JOBS=16
Examples/Scripts/Python/purdue_af/build.sh`.

## 4. Run one job locally

To check the build works, run a small 10-event test:

```console
$ cd /work/users/$USER/acts_tau3mu
$ source build/python/setup.sh
$ source build/thirdparty/OpenDataDetector/this_odd.sh
$ cd Examples/Scripts/Python
$ python3.11 full_chain_odd_tau3mu.py --ttbar --events 10 --rs 42 \
      --output /tmp/odd_test --no-output-root --no-output-obj
$ ls /tmp/odd_test
```

Or, to run a single full production job the same way it will later run on
a Dask worker (same seed-hashing as `../acts_tau3mu_submit.sh`, output
tarred to `.purdue-af/output/`):

```console
$ cd /work/users/$USER/acts_tau3mu
$ Examples/Scripts/Python/purdue_af/run_one_job.sh 0 10 20
$ tar -tzf .purdue-af/output/odd_output_tau3mu_run_0.tar.gz
```

(the three arguments are job index, number of events, and pileup -- the
example above runs a quick 10-event/PU20 job; drop the last two arguments
to get the full 2000-event/PU200 defaults used in production).

## 5. Run a production campaign on a Dask Gateway cluster

Instead of submitting a SLURM array (`../submitSLURM.py`), fan jobs out
across a Dask Gateway cluster on Kubernetes. Each task runs
`run_one_job.sh` as a subprocess on a worker.

1. Create a Dask cluster (via the Purdue AF agentic-interface's
   `create_dask_cluster`, or the equivalent dashboard/notebook flow), with:
   - `pixi_project` set to `/work/users/$USER/acts_tau3mu/.purdue-af/daskenv`
   - `worker_cores` / `worker_memory` sized to one job (the original SLURM
     jobs requested 10 cores each; each job here is a single
     `full_chain_odd_tau3mu.py` process). `worker_cores=4`/`worker_memory=8`
     (GiB) is a tested-safe starting point for the 2000-event/PU200 default.
   - `env` set to
     `{"DASK_DISTRIBUTED__WORKER__RESOURCES__TAU3MU_SLOT": "1"}` --
     **required**. Without it, Dask schedules up to `worker_cores` jobs
     concurrently on the same worker (it has no idea each job is itself a
     full multi-core, multi-GB ACTS subprocess rather than a lightweight
     function call), which reliably OOM-kills them (exit 137) the moment
     more than one lands on the same worker at once. This makes each
     worker advertise exactly one slot, and `run_dask_production.py` tags
     every job with it so only one job ever runs per worker at a time.
   - `run_one_job.sh` sizes each job's thread count to the worker's CPU
     limit (read from the pod's cgroup), not to the CPUs the job can see:
     inside a pod those are the whole node's 128-256 cores, and ACTS's
     default of one thread per visible CPU keeps that many PU200 events in
     memory at once -- far past an 8 GiB worker, so every job is OOM-killed
     (exit 137) even with one job per worker. Set `TAU3MU_THREADS` in the
     cluster `env` to override it.
   - note the cluster name it gives you, e.g. `cms.xxxxxxxx`

2. Run the driver, filling in that cluster name:

   ```console
   $ cd /work/users/$USER/acts_tau3mu/.purdue-af/daskenv
   $ pixi run python ../../Examples/Scripts/Python/purdue_af/run_dask_production.py \
         --cluster-name cms.xxxxxxxx --n-jobs 500 --events-per-job 2000 --pu 200
   ```

   `--n-jobs`/`--events-per-job`/`--pu` default to the original campaign's
   500 jobs x 2000 events x PU200, so they can be omitted to match it
   exactly. Output tars land in `.purdue-af/output/` (override with the
   `TAU3MU_OUTPUT_DIR` environment variable).

   For the minimum-bias background sample add `--sample minbias`, with a
   `--start-index` range that doesn't overlap the signal jobs' (each job's
   seed is derived from its index), e.g. `--sample minbias --start-index
   300000`. Its tars are named `odd_output_minbias_run_<N>.tar.gz`.

   Jobs run with ACTS's floating-point-exception monitoring switched off
   (`ACTS_SEQUENCER_DISABLE_FPEMON=1` in `run_one_job.sh`). This build can't
   resolve stack traces to source lines, so ACTS's masks for known-benign
   FPEs never match, and a single harmless underflow in Fatras would fail an
   entire job ("Encountered 1 unmasked FPEs").

Output is slimmed for muon-system studies: only hits and measurements in
the muon-system volumes (4, 52, 53) are kept, with
`measurement-simhit-map.csv` renumbered to point at the rows of the slimmed
`measurements.csv`/`hits.csv`; the particle tables keep only particles that
hit them plus the signal vertex; `cells.csv` and reconstruction are off; and
the tar is gzipped -- about 1.3 MB per event, ~13x smaller than the full CSV
output. `full_chain_odd_tau3mu.py` and `full_chain_odd_minbias.py` do this
themselves (`--muon-system-only`, on by default; pass
`--no-muon-system-only` for the full output) via `../muon_system_slim.py`,
which can also slim an existing production tar
(`muon_system_slim.py tar <in.tar> <out.tar.gz>`).

Hits are the simulation truth: where a particle crossed a sensitive
surface. Measurements are what digitization makes of them, and only exist
for volumes in the digitization config. Both scripts default to
`Examples/Configs/odd-muon-digi-smearing-config.json`: the ODD tracker
config plus Gaussian smearing of the muon drift tubes (cylinder surfaces;
local0 = r*phi around the wire, sigma 0.1 mm; local1 = along the wire,
sigma 10 mm; both clipped at 3 sigma). These widths are placeholders --
edit the three muon entries at the end of that file to change them.

Each job also writes `detectors.csv` (with the small `layer-volumes.csv` and
`surface-grids.csv`): the position, orientation and bounds of every surface,
keyed by `geometry_id`, which tools need to interpret hits and measurements.
The geometry is identical for every event and every job, so it is written
once per job rather than per event (~18 MB, ~1 MB gzipped).

At PU200 this runs at roughly 1.75 s/event (measured on a 4-core worker),
so size the worker count and `--n-jobs`/`--events-per-job` split to the
time and compute budget available before launching a full run.

## 6. Regenerating the material map (only after geometry changes)

Fatras only knows the material in the ODD's `data/odd-material-maps.root`.
The map shipped with the ODD fork covers the tracker, the solenoid and the
calorimeters (as passive layers in the barrel, discs in the endcap gaps);
it has to be redone whenever the tracking geometry changes. This needs the
Geant4-enabled build (`WITH_GEANT4=1 ./build.sh`, into `build-g4/`):

```console
$ source build-g4/python/setup.sh; source build-g4/thirdparty/OpenDataDetector/this_odd.sh
$ M=/work/users/$USER/material; P=Examples/Scripts/Python/purdue_af
$ # 1. dump the tracking geometry and build the mapping config from it
$ python3.11 $P/odd_muon_material.py dump --output $M
$ python3.11 $P/make_material_mapping_config.py $M/geometry-map.json \
      $ODD_PATH/config/odd-material-mapping-config.json $M/mapping-config.json
$ # 2. record: Geant4 geantinos through the full DD4hep geometry (fast:
$ #    ~2 min per 40k geantinos; run several seeds in parallel, then hadd)
$ python3.11 $P/odd_muon_material.py record --events 40 --tracks 1000 --seed 1001 --output $M/rec/part1
$ hadd $M/geant4_material_tracks.root $M/rec/part*/geant4_material_tracks.root
$ # 3. map onto the tracking geometry and convert to ROOT for the ODD
$ python3.11 $P/odd_muon_material.py map --config $M/mapping-config.json --input $M --output $M/map
$ python3.11 $P/odd_muon_material.py to-root --input $M/map/odd-muon-material-map.json \
      --output $ODD_PATH/data/odd-material-maps.root
```

The map in the fork was made this way from 480k geantinos (12 x 40k).

Hadrons: Fatras has no nuclear interactions, so on its own the calorimeter
material only slows hadrons by ionisation (~2 GeV) and pions above a few GeV
reach the muon system. Both generation scripts therefore enable Fatras'
`HadronicAbsorption` process (`--hadronic-absorption`, on by default): each
hadron is absorbed after an exponentially distributed path in nuclear
interaction lengths, without secondaries. With it, no hadrons reach the muon
system (the barrel calorimeter is ~11 interaction lengths).

Electromagnetic containment: each calorimeter is collapsed onto a few
material surfaces (one cylinder per barrel; 2 ECal and 3 HCal discs per
endcap), and Fatras starts secondaries *on* a surface without the rest of its
material -- so e.g. the e+e- pair of a photon converting on the last HCal
disc would escape to the muon endcaps (~125 electrons per PU200 event), where
in reality the shower absorbs it. Both scripts therefore drop electrons,
positrons and photons created within a slab of at least 10 radiation lengths
(`--em-containment-x0`, `inf` disables). The thickest single slab in the
tracker is ~3 X0 and in the solenoid ~7 X0; each calorimeter surface carries
tens of X0. With absorption and containment, the muon-system hits of
minimum-bias PU200 events are muons only; muons themselves are unaffected
(checked with a muon gun: identical with both switched off).

## 7. Realistic pileup background: Geant4 library, mixing, calibration

Fatras pileup has no slow neutrons, no photon background and no albedo, so
the muon-system background for the tau3mu trigger studies is built from full
Geant4 instead and mixed into events afterwards. The pieces:

- **Geometry** (ODD fork, branch `tau3mu_muon_system`): a CMS-like iron
  return yoke between the muon stations, endcap iron discs, an HF-like
  absorber behind the endcaps with YE4-like and borated-polyethylene
  shielding, forward shielding and a concrete cavern (`ODDShielding`), plus
  `data/odd-bfield-map.txt`, the solenoid field with its iron return, from
  `../odd_bfield_map.py`. The generation scripts use the map by default
  (`--bfield constant` for the old uniform 2 T).
- **Hit library**: 50k single minimum-bias collisions through Geant4
  (`QGSP_BERT_HP`, tracked to 1 ms, muon-tube hits only), made with
  `geant4_minbias_benchmark.py` by `background/run_library.py` /
  `background/run_library_job.sh` on Dask (8 GiB one-core workers, ~50 s
  and ~4 GB per collision), then converted with
  `../muon_pu_mixer.py convert`.
- **Signal**: tau3mu events with pileup 0 (`background/run_signal_v5.py`),
  since the mixer supplies all pileup.
- **Mixing and digitization** (`../muon_pu_mixer.py mix`): Poisson(200)
  library collisions per BX over all BXs that reach the readout window,
  slow hits as a pooled Poisson component, CMS-DT-like drift times, dead
  time, efficiency and noise (CMS ZeroBias rates), tubes beyond |eta| = 2.8
  masked. Writes the usual production files plus `tubedigis.csv` (digi
  time, drift radius, source: 0 signal / 1 prompt pileup / 2 slow pileup /
  3 noise, BX, PDG).
- **Calibration** (`../muon_bkg_calibration.py`): even with the yoke and
  shielding, ODD's Geant4 fluxes stay above CMS (neutrons 2-50x, photons
  2-500x vs. the CMS Phase-2 muon TDR, CMS-TDR-016), and its thick tubes
  turn flux into more hits than CMS chambers. Each pileup contribution is
  therefore kept with a per-region probability that brings the background
  hit rate to CMS's: DT ZeroBias data per station and wheel in the barrel,
  CSC ZeroBias station averages shaped in |eta| like the TDR photon flux in
  the endcap. Mixed PU200 events reproduce the targets to 0.7-1.3 in every
  region. Signal and noise are not thinned.

`background/mix_training_task.sh` mixes one signal file or 1000 pure-pileup
events (`xargs -P 8 -L 1` over a task list). The scripts in `background/`
hard-code the paths of the production they were used for; adjust them for
another account.

Datasets made this way (under `/depot/cms/users/schul105/`):
`tau3mu_bkg_library_v5` (+ `_npz`, with the calibration), `tau3mu_signal_v5`,
and the mixed training samples `tau3mu_mixed_v5/{signal,minbias}`
(35.5k signal, 50k background events at PU200).
