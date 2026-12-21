"""The panel: a small touch screen by the turntable (docs/panel.md). It shows the track playing and how it was
identified, a countdown when the music stops while listeners are tuned in, the catalog's questions for a while, and
nothing at all when the turntable is idle.

The host side (this package) folds the event feed into a screen and speaks the serial protocol
(contracts/schemas/panel_frame.schema.json) to the panel's firmware (firmware/panel-cyd)."""
