"""Archive: lossless recordings of every side, the best take of each kept and trimmed (decision 48).

levels  - loudness of raw PCM (stdlib only: runs on a Pi before anything else is installed)
recorder - follows the identifier's side state, writes one FLAC + manifest per take (pre/post-roll included)
keeper  - picks each side's best take, trims it, keeps fill takes for songs it lacks, prunes spare takes after their grace period"""
