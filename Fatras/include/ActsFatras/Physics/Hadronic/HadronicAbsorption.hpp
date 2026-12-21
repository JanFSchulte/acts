// This file is part of the ACTS project.
//
// Copyright (C) 2016 CERN for the benefit of the ACTS project
//
// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

#pragma once

#include "Acts/Definitions/PdgParticle.hpp"
#include "ActsFatras/EventData/Particle.hpp"

#include <cstdlib>
#include <limits>
#include <random>
#include <utility>
#include <vector>

namespace ActsFatras {

/// Absorption of hadrons through inelastic nuclear interactions.
///
/// A deliberately simple stand-in for nuclear interactions: a hadron travels
/// an exponentially distributed amount of material, measured in nuclear
/// interaction lengths, and is then absorbed without producing secondaries.
/// This stops hadrons in a calorimeter with the right survival probability
/// exp(-L/lambda); it does not describe the hadronic shower itself.
struct HadronicAbsorption {
  /// Generate the path limits: none in X0, an exponential free path in L0.
  ///
  /// @param [in, out] generator The random number generator
  /// @param [in] particle The particle about to propagate
  /// @return Absolute (accumulated) X0 and L0 limits
  template <typename generator_t>
  std::pair<double, double> generatePathLimits(generator_t &generator,
                                               const Particle &particle) const {
    constexpr double kNoLimit = std::numeric_limits<double>::infinity();
    if (!isHadron(particle.pdg())) {
      return {kNoLimit, kNoLimit};
    }
    std::exponential_distribution<double> freePathInL0(1.);
    return {kNoLimit, particle.pathInL0() + freePathInL0(generator)};
  }

  /// Absorb the hadron: its momentum is set to zero, so the process's output
  /// selector (a minimum-momentum cut) ends its propagation.
  ///
  /// @param [in, out] particle The absorbed hadron
  /// @return Always true, the interaction occurred
  template <typename generator_t>
  bool run(generator_t & /*generator*/, Particle &particle,
           std::vector<Particle> & /*generated*/) const {
    particle.setAbsoluteMomentum(0.);
    return true;
  }

  /// Mesons and baryons: PDG codes with at least three digits, excluding
  /// nuclei and ions (ten-digit codes).
  static bool isHadron(Acts::PdgParticle pdg) {
    const int absPdg = std::abs(static_cast<int>(pdg));
    return absPdg >= 100 && absPdg < 1000000000;
  }
};

}  // namespace ActsFatras
