#!/bin/bash
# One tau3mu signal job for the v5 geometry (CMS-like yoke, forward
# shielding, field map, v5 material map): the signal vertex only (pileup 0),
# since the pileup comes from the Geant4 library via muon_pu_mixer.py.
#   run_signal_v5_job.sh <job_index> <n_events> <output_dir>
NJOB=$1; NEVENTS=${2:-2000}; OUTBASE=${3:-/depot/cms/users/schul105/tau3mu_signal_v5}
# same per-job seed hash as purdue_af/run_one_job.sh
h=$(( NJOB ^ 0x9E3779B9 )); h=$(( (h ^ (h >> 16)) & 0xFFFFFFFF )); h=$(( (h * 0x85ebca6b) & 0xFFFFFFFF ))
h=$(( (h ^ (h >> 13)) & 0xFFFFFFFF )); h=$(( (h * 0xc2b2ae35) & 0xFFFFFFFF )); SEED=$(( (h ^ (h >> 16)) & 0xFFFFFFFF ))
W=/work/users/schul105/acts_tau3mu
source /cvmfs/sft.cern.ch/lcg/views/LCG_107/x86_64-el8-gcc11-opt/setup.sh >/dev/null 2>&1
export LD_LIBRARY_PATH="$W/gccenv/.pixi/envs/default/lib:$LD_LIBRARY_PATH"
source $W/build/python/setup.sh >/dev/null
source $W/build/thirdparty/OpenDataDetector/this_odd.sh >/dev/null
export ODD_PATH=$W/odd-v5
export ACTS_SEQUENCER_DISABLE_FPEMON=1
TMP=$(mktemp -d /tmp/sig5_${NJOB}.XXXXXX); trap 'rm -rf "$TMP"' EXIT
cd $W/src/Examples/Scripts/Python
python3.11 full_chain_odd_tau3mu.py --ttbar --ttbar-pu 0 --events $NEVENTS --rs $SEED --threads 1 \
    --output $TMP/odd_output_tau3mu_run_$NJOB --no-output-root --no-output-obj > $TMP/job.log 2>&1
RC=$?
[ $RC -ne 0 ] && { echo "job $NJOB failed rc=$RC"; tail -20 $TMP/job.log; exit $RC; }
grep "muon_system_slim" $TMP/job.log
cp $TMP/job.log $TMP/odd_output_tau3mu_run_$NJOB/
NAME=odd_output_tau3mu_run_$NJOB.tar.gz
tar -czf $TMP/$NAME -C $TMP odd_output_tau3mu_run_$NJOB || exit 1
for try in 1 2 3 4 5; do
    mkdir -p $OUTBASE && cp $TMP/$NAME $OUTBASE/.$NAME.part && mv $OUTBASE/.$NAME.part $OUTBASE/$NAME \
        && { echo "DONE job=$NJOB seed=$SEED"; exit 0; }
    echo "copy attempt $try failed"; sleep $((60 * try))
done
exit 1
