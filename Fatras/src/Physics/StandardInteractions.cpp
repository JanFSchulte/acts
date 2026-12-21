// This file is part of the ACTS project.
//
// Copyright (C) 2016 CERN for the benefit of the ACTS project
//
// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

#include "ActsFatras/Physics/StandardInteractions.hpp"

#include <algorithm>
#include <limits>

ActsFatras::StandardChargedElectroMagneticInteractions
ActsFatras::makeStandardChargedElectroMagneticInteractions(
    double minimumAbsMomentum) {
  StandardChargedElectroMagneticInteractions pl;
  pl.get<detail::StandardBetheBloch>().selectOutputParticle.valMin =
      minimumAbsMomentum;
  pl.get<detail::StandardBetheHeitler>().selectOutputParticle.valMin =
      minimumAbsMomentum;
  pl.get<detail::StandardBetheHeitler>().selectChildParticle.valMin =
      minimumAbsMomentum;
  return pl;
}

ActsFatras::StandardChargedInteractions
ActsFatras::makeStandardChargedInteractions(double minimumAbsMomentum) {
  StandardChargedInteractions pl;
  pl.get<detail::StandardBetheBloch>().selectOutputParticle.valMin =
      minimumAbsMomentum;
  pl.get<detail::StandardBetheHeitler>().selectOutputParticle.valMin =
      minimumAbsMomentum;
  pl.get<detail::StandardBetheHeitler>().selectChildParticle.valMin =
      minimumAbsMomentum;
  // absorption sets p = 0, which must fail the cut even for a zero minimum
  pl.get<detail::StandardHadronicAbsorption>().selectOutputParticle.valMin =
      std::max(minimumAbsMomentum, std::numeric_limits<double>::min());
  pl.get<detail::StandardHadronicAbsorption>().selectChildParticle.valMin =
      minimumAbsMomentum;
  return pl;
}

ActsFatras::StandardNeutralElectroMagneticInteractions
ActsFatras::makeStandardNeutralElectroMagneticInteractions(
    double minimumAbsMomentum) {
  StandardNeutralElectroMagneticInteractions pl;
  pl.get<detail::StandardPhotonConversion>().selectOutputParticle.valMin =
      minimumAbsMomentum;
  pl.get<detail::StandardPhotonConversion>().selectChildParticle.valMin =
      minimumAbsMomentum;
  return pl;
}
