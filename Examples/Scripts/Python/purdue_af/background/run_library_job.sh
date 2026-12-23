#!/bin/bash
# One PU-library job: N single minimum-bias collisions through full Geant4
# (QGSP_BERT_HP, tracking to 1 ms, muon-tube hits only), staged in local /tmp
# and copied to /depot as one tar.gz.
#   run_library_job.sh <job_index> <n_collisions> <output_dir> [extra benchmark args]
JOB=$1; N=${2:-100}; OUT=${3:-/depot/cms/users/schul105/tau3mu_bkg_library}; EXTRA=${4:-}
W=/work/users/schul105/acts_tau3mu
source /cvmfs/sft.cern.ch/lcg/views/LCG_107/x86_64-el8-gcc11-opt/setup.sh >/dev/null 2>&1
export LD_LIBRARY_PATH="$W/gccenv/.pixi/envs/default/lib:$LD_LIBRARY_PATH"
source $W/build-g4/python/setup.sh >/dev/null
source $W/build-g4/thirdparty/OpenDataDetector/this_odd.sh >/dev/null
export ODD_PATH=$W/odd-dev
TMP=$(mktemp -d /tmp/pulib_${JOB}.XXXXXX); trap 'rm -rf "$TMP"' EXIT
cd $TMP
# distinct seeds per job (< 2^32 up to job ~42000); events within a job get seed+event
python3.11 $W/library/geant4_minbias_benchmark.py --events $N \
    --seed $(( 100003 * (JOB + 1) )) --physics-list QGSP_BERT_HP \
    --kill-after-ns 1000000 $EXTRA --output $TMP/pulib_$JOB > $TMP/job.log 2>&1
RC=$?
grep -E "BENCHMARK" $TMP/job.log
[ $RC -ne 0 ] && { echo "job $JOB failed rc=$RC"; tail -20 $TMP/job.log; exit $RC; }
cp $TMP/job.log $TMP/pulib_$JOB/
# build the tarball locally, then copy under a temporary name and rename, so
# a partial file never looks finished; retry, as /depot NFS has transient
# permission-denied faults
NAME=pulib_$(printf %04d $JOB).tar.gz
tar -czf $TMP/$NAME -C $TMP pulib_$JOB || exit 1
for try in 1 2 3 4 5; do
    mkdir -p $OUT && cp $TMP/$NAME $OUT/.$NAME.part && mv $OUT/.$NAME.part $OUT/$NAME \
        && { echo "DONE job=$JOB"; exit 0; }
    echo "copy attempt $try failed"; sleep $((60 * try))
done
exit 1
