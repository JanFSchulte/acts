#!/bin/bash
# One training-dataset mixing task:
#   mix_training_task.sh signal <job>     mixes tau3mu_signal_v5/odd_output_tau3mu_run_<job>.tar.gz
#   mix_training_task.sh minbias <chunk>  makes 1000 pure-pileup events (event numbers chunk*1000 ...)
# Output: /depot/cms/users/schul105/tau3mu_mixed_v5/<kind>/<name>.tar.gz, staged in local scratch.
KIND=$1; I=$2
OUT=/depot/cms/users/schul105/tau3mu_mixed_v5/$KIND
NPZ=/depot/cms/users/schul105/tau3mu_bkg_library_v5_npz
LOCAL=${MIX_LOCAL:?}
PY=/work/pixi/global/.pixi/envs/default/bin/python
cd /home/schul105/ACTS/muons/acts/Examples/Scripts/Python
COMMON=(--detectors /work/users/schul105/acts_tau3mu/geometry_v5/detectors.csv --library "$LOCAL/npz/*.npz"
  --noise-targets /work/users/schul105/cmssw-bkg/zb/cms_muon_noise_background_targets.json
  --calibration $NPZ/calibration_v5_pu200.npz --max-abs-eta 2.8)
if [ $KIND = signal ]; then
    NAME=mixed_tau3mu_run_$I
    # seeds 1000000 + job: distinct from the background's (1) and per signal file,
    # since production jobs reuse event numbers
    ARGS="--signal /depot/cms/users/schul105/tau3mu_signal_v5/odd_output_tau3mu_run_$I.tar.gz --seed $((1000000 + I))"
else
    NAME=mixed_minbias_chunk_$(printf %03d $I)
    ARGS="--events 1000 --skip $((I * 1000)) --seed 1"
fi
[ -s $OUT/$NAME.tar.gz ] && { echo "skip $NAME"; exit 0; }
D=$LOCAL/work/$NAME; rm -rf $D
$PY muon_pu_mixer.py mix "${COMMON[@]}" $ARGS --output $D > $D.log 2>&1 || { echo "FAIL $NAME"; tail -3 $D.log | cut -c1-300; exit 1; }
cp $D.log $D/mixer.log
tar -czf $D.tar.gz -C $LOCAL/work $NAME && mkdir -p $OUT && cp $D.tar.gz $OUT/.$NAME.tar.gz.part \
    && mv $OUT/.$NAME.tar.gz.part $OUT/$NAME.tar.gz && echo "ok $NAME $(tail -1 $D.log | cut -c1-120)"
rm -rf $D $D.tar.gz $D.log
