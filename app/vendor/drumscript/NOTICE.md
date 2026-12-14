# DrumScript DSP subset

Source: https://github.com/DrumScript/DrumScript (DrumScript contributors).
License: Apache-2.0, complete license included in LICENSE.
Source distribution: PyPI drumscript 0.2.1 wheel, SHA-256
`a206a5e60ab7f9551a70aabbfa305df7a882a7455e190181cddc7242f93a81de`.

Derived from drum_classifier/classify.py (extract_features and classify_events),
audio_processor/onset_detector.py (detect_onsets), and required assignments in
notation_generator/constants.py. Sonarpush changes: relative imports; removed
unused functions, CLI examples, historical commented code and stdout prints;
AST/ruff formatting; optional progress callback in classification loop and result-list type annotation.
Classification rules and onset thresholds retained. No downloaded model weights.

The subset avoids upstream eager imports for PDF/score generation and duplicate
Demucs installation. Full package requires numpy<2 and torch<2.9; Sonarpush uses
its existing numpy/librosa/scipy runtime and verifies this subset with real audio.
Updates require review of license, thresholds, compatibility and regression tests.
