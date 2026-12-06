# AeroPredict — Sensor Attribution (Captum Integrated Gradients)

- Windows analysed: **512** (of 15631)
- Input shape: `(window=50, sensors=21)`
- Baseline: zero window (all sensors at scaled minimum)
- IG convergence delta (mean abs): `0.155649`

## Top sensors driving RUL

| Rank | Sensor | Meaning (Saxena 2008, Table 2) | IG share | Saliency | GradientShap |
|-----:|--------|--------------------------------|---------:|---------:|-------------:|
| 1 | s11 | Ps30 — HPC outlet static pressure | 10.34% | 125.2841 | 46.8108 |
| 2 | s4 | T50 — LPT outlet total temp | 9.75% | 108.6887 | 44.0542 |
| 3 | s15 | BPR — bypass ratio | 8.88% | 99.1875 | 40.1804 |
| 4 | s12 | phi — fuel flow / Ps30 | 8.70% | 82.4629 | 39.0757 |
| 5 | s2 | T24 — LPC outlet total temp | 7.67% | 87.7053 | 34.6289 |
| 6 | s7 | P30 — HPC outlet total pressure | 7.52% | 72.6513 | 33.8262 |
| 7 | s17 | htBleed — bleed enthalpy | 7.01% | 82.2609 | 31.6211 |
| 8 | s20 | W31 — HPT coolant bleed | 6.32% | 65.8807 | 28.4017 |
| 9 | s21 | W32 — LPT coolant bleed | 6.26% | 63.4443 | 28.1479 |
| 10 | s9 | Nc — physical core speed | 5.94% | 145.4075 | 26.6447 |
| 11 | s3 | T30 — HPC outlet total temp | 5.73% | 69.2857 | 25.8350 |
| 12 | s8 | Nf — physical fan speed | 5.11% | 90.3660 | 23.1487 |
| 13 | s14 | NRc — corrected core speed | 5.11% | 108.5875 | 22.9205 |
| 14 | s13 | NRf — corrected fan speed | 4.67% | 76.0120 | 21.1347 |
| 15 | s6 | P15 — bypass-duct total pressure | 0.99% | 6.3532 | 4.4339 |
| 16 | s18 | Nf_dmd — demanded fan speed | 0.00% | 3.0194 | 0.0341 |
| 17 | s19 | PCNfR_dmd — demanded corrected fan speed | 0.00% | 3.7494 | 0.0431 |
| 18 | s10 | epr — engine pressure ratio (P50/P2) | 0.00% | 3.6688 | 0.0364 |
| 19 | s16 | farB — burner fuel-air ratio | 0.00% | 5.8408 | 0.0698 |
| 20 | s5 | P2 — fan inlet pressure | 0.00% | 4.0199 | 0.0428 |
| 21 | s1 | T2 — fan inlet total temp | 0.00% | 2.6239 | 0.0281 |

## Method

Integrated Gradients integrates `∂output/∂sensor` along a path from a zero baseline to the real window, then sums over the 50-cycle time axis. Saliency (raw gradient magnitude) and GradientShap (baseline-sampled) are shown as cross-checks; agreement across all three indicates a robust ranking.
