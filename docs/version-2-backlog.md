# Version 2 backlog (after the 2026 season)

The 2026 engine is frozen so the season grade is a true grade. Items here are evaluated against the full season's
ledger before anything changes in the math.

## RB anytime touchdown: opponent touchdowns-allowed as its own weight

**Status:** parked 11/22, evidence file opened 12/10. Not in the number; stated in every "why" since v7.

**What the model does today:** the back's own TD rate (shrunk toward the league average) scaled by the team's implied
points. The opponent's defense only enters through the market total.

**The hypothesis:** scale the rate by the opponent's touchdowns-allowed-to-backs relative to the league average, so a
1.4-a-game defense pulls a 67% call into the mid-50s and a 2.6-a-game defense lifts one.

**Evidence file, Week 14 (card of Wed Dec 9):**

| Back | Opp | Opp TDs/game to backs (rank) | Opp rush yds/game (rank) | Cyrus | Note |
|---|---|---|---|---|---|
| Derrick Henry | TB | 2.0 (7th-fewest) | 90 (4th-fewest) | 63% Moderate | QB status not on the Wednesday injury report |
| Kenneth Walker III | CIN | 2.0 (7th-fewest) | 127 (9th-most) | 63% Moderate | yards-soft, scores-average |
| Christian McCaffrey | LA | 1.4 (2nd-fewest) | 92 (5th-fewest) | 67% Moderate | the genuine outlier defense |

Owner's working rule for his own picks meanwhile: Moderate against a top-10 touchdowns-allowed defense is a pass.

**The test (after the season):** rebuild the opponent's touchdowns-allowed rank at the time of each call from nflverse,
split every graded Strong/Moderate RB call into top-10 vs the rest, and compare hit rates. If the top-10 group hits
well below the rest, fit the weight; if not, the eye test was right about individual rows and wrong as a rule.

## Also parked for 2.0 (recorded earlier)

- Red-zone touches inside the RB touchdown evaluation.
- Rosters/depth charts for RB1/RB2/RB3 (and WR/TE) to judge starters vs backups; 2+ touchdown calls.
- Weights for missing offensive starters (WR1/2/3, TE, RB, each OL slot), recorded on every call since v9.
- QB passing yards rebuilt on pass attempts x yards per attempt vs the opponent's yards allowed per attempt;
  secondary injuries and style-of-offense matchups.
- Weekly "long shot" pick (secondary player outrunning the starter's usage).
