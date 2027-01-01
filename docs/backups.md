# Backups

Every component that keeps data backs itself up (decision 86):

| Component | What | Setting |
|---|---|---|
| **prints** | `prints.sqlite3` | `[prints] backup_dir`, `backup_keep` (3) |
| **catalog** | `catalog.sqlite3` + `covers/` | `[catalog] backup_dir`, `backup_keep` (7) |
| **web-api** | the event log, requests and party state (`events.sqlite3`) | `[web_api] backup_dir`, `backup_keep` (7) |
| **intake** | `intake.sqlite3` + `photos/` + `crops/` | `[intake] backup_dir`, `backup_keep` (7) |

An empty `backup_dir` means `<data>/backup`: on the same disk as the data, which protects against mistakes but not
against losing the disk. Point it at another disk or a NAS mount on the component's own host if you can (each component writes its own backups; none depends on another to keep them).
Under Compose, mount the other disk at `/backup` (the commented line in `compose.yml`'s `x-component`) and set
each `backup_dir` under it (`/backup/catalog`, ...).

Nothing else needs one:
- **archive** and **sessions** write their audio to their destination (normally a NAS) already.
- **public**, **identifier** and **hls** keep only state that rebuilds itself.

## When

- **Daily:** a component backs itself up when its last backup is a day old, checked every 10 minutes. The first one
  happens right after it starts.
- **On demand:** each of these components has a **Back up now** action on the console's Components page (or
  `needlestack status <component> backup`). It makes the snapshot right away and answers once it's
  written.
- **Status:** turns yellow when the last backup failed or is over two days old. The time and any error are kept in
  the component's own data directory, so status still answers when the destination is unreachable.

## What a snapshot is

Each snapshot is a directory, `<backup_dir>/<component>-YYYYMMDD/`.

| Entry | What it is |
|---|---|
| `manifest.json` | the component, its version, the time and sizes |
| `<name>.sqlite3` | each database, from SQLite's online backup: a consistent copy taken while the component runs. It only counts if it passes `PRAGMA integrity_check`. |
| `<name>/` | each directory, copied. A file unchanged since the previous snapshot is hard-linked to it, so a day costs only what changed. |

- A snapshot is built as `.<component>-YYYYMMDD.tmp` and renamed when it is complete, so a half-made one never looks
  real.
- Backing up again the same day replaces that day's snapshot.
- The newest `backup_keep` snapshots are kept.

## Restoring

1. Stop the component.
2. Copy `<name>.sqlite3` over its database and delete any `-wal` / `-shm` files beside it.
3. Copy the directories back.
4. Start the component.

The catalog tells web-api what changed while it was down (`catch_up`), so a restored catalog republishes itself.

- **prints:** don't delete `prints.sqlite3.highwater` beside the database. It remembers the highest play id ever
  handed out, so plays opened after the restore get new ids rather than reusing ones given since the snapshot
  (other components keep those ids forever). See [the prints database](prints.md#schema).
- **web-api:** likewise keep `events.sqlite3.highwater`: seq numbering carries on above everything handed out, so
  followers (catalog, outputs, ha, mqtt) that had read past the backup's end still get the events that come next.
  If the file is lost with the disk, a follower whose position is past the restored log's end moves back to it (and
  one that sees a different log id reads the new log from its start); see [events.md](events.md).
