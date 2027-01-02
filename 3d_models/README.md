# 3D models for teensy_synthesizer_v1

The board file looks for its non-KiCad models in this folder.

Made for this project (sizes from datasheets, product photos and the footprints, good for looking and rough fit, not for exact clearances):
PCM1808, PCM5102A, INA226, INMP441, MCP4728 and OLED modules, Thonkiconn jacks, Alpha 9 mm pot, Bourns PEC11R encoder, and the pins and colours for the Teensy.

Two manufacturer files are not in git because this repository is public. Put them in this folder by hand on a new computer:
- `Teensy_4.1_Assembly.STEP` (PJRC Teensy 4.1 assembly, also in jannett-kicad-libraries/jannett_3d_models)
- `KCDX-5S-N_rA3.IGS` (Kycon KCDX-5S-N, from Kycon)

The barrel jack uses KiCad's own generic `BarrelJack_Horizontal.step`, turned to fit.

`tools/make_models.py` rebuilds the models (`pip install cadquery`). `tools/apply_models.py` writes the model links into the board or the footprint library.
