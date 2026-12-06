# AeroPredict — Sensor Attribution (Captum Integrated Gradients)

- Windows analysed: **64** (of 15631)
- Input shape: `(window=50, sensors=21)`
- Baseline: zero window (all sensors at scaled minimum)
- IG convergence delta (mean abs): `0.213852`

## Top sensors driving RUL

| Rank | Sensor | IG share | Saliency | GradientShap |
|-----:|--------|---------:|---------:|-------------:|
| 1 | s11 | 10.85% | 103.8208 | 41.6342 |
| 2 | s4 | 10.11% | 89.9254 | 38.8161 |
| 3 | s15 | 9.14% | 82.0664 | 35.0689 |
| 4 | s12 | 8.17% | 68.1412 | 31.4273 |
| 5 | s2 | 7.93% | 72.6676 | 30.4429 |
| 6 | s7 | 7.13% | 60.0819 | 27.4151 |
| 7 | s17 | 7.12% | 68.1387 | 27.3147 |
| 8 | s20 | 5.99% | 54.3914 | 23.0349 |
| 9 | s21 | 5.94% | 52.3691 | 22.8653 |
| 10 | s3 | 5.85% | 57.0166 | 22.4832 |
| 11 | s9 | 5.65% | 120.4301 | 21.8552 |
| 12 | s8 | 5.42% | 74.4129 | 20.7523 |
| 13 | s13 | 4.91% | 62.6501 | 18.7988 |
| 14 | s14 | 4.81% | 90.2013 | 18.6253 |
| 15 | s6 | 0.98% | 5.3616 | 3.7657 |
| 16 | s18 | 0.00% | 2.4382 | 0.0318 |
| 17 | s19 | 0.00% | 3.1064 | 0.0395 |
| 18 | s10 | 0.00% | 3.0255 | 0.0346 |
| 19 | s16 | 0.00% | 4.9757 | 0.0611 |
| 20 | s5 | 0.00% | 3.2180 | 0.0370 |
| 21 | s1 | 0.00% | 2.2232 | 0.0260 |

## Method

Integrated Gradients integrates `∂output/∂sensor` along a path from a zero baseline to the real window, then sums over the 50-cycle time axis. Saliency (raw gradient magnitude) and GradientShap (baseline-sampled) are shown as cross-checks; agreement across all three indicates a robust ranking.
