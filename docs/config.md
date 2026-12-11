# vinyl.toml (draft)

One file, a section per component; each component reads only its own section plus `[urls]`. Secrets come from
the environment (`VINYL_*`), never the file. A JSON Schema + example-config test will be added with the first
component that reads it (see testing.md: no config key without a test).

```toml
[site]      title = "Our Records"
[urls]      web_api = "http://pi.local:8080"   catalog = "http://pi.local:8081"   identifier = "http://pi.local:8082"
[capture]   device = "hw:1,0"   bitrate = 192
[identifier] retain_days = 180   pending_days = 365   recognizers = []        # e.g. ["shazam"]
[catalog]   commit_rule = "handful"   handful = 3
[outputs.site_publish] enabled = false
[outputs.events]       enabled = false   mqtt = ""   webhooks = []
[outputs.hls]          enabled = false
[exposure]  kind = "none"     # none | tailscale-funnel | proxy
```
