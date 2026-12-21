# GrowDesk MCP deployment templates

These are install-time templates only. Nothing here has been installed, started, reloaded, or deployed. No environment-file values or database contents were read.

The dedicated services bind Go to `127.0.0.1:3092` and Next to `127.0.0.1:3091`. The Go listener is private: the Nginx fragment sends only the listed public MCP/OAuth paths to Next. It has no `/api/` or `/api/v1/` wildcard proxy.

The systemd units consume these existing files through `EnvironmentFile=` without exposing their contents in this bundle:

- Go, in order: `/home/ubuntu/Github/baby_panel_for_cecilia/.env`, then `/home/ubuntu/growdesk/api.env`.
- Web: `/home/ubuntu/Github/baby_panel_for_cecilia/.env`.

Only the Go launcher reads the non-secret variable-name list at `/home/ubuntu/growdesk/push-releases/web-push-20261006/environment-strip-names.json`; it removes those names and then forces the dedicated API settings. The Web launcher does not apply that API strip list. It preserves Web feature settings inherited from systemd, including `TAVILY_API_KEY` and `LLM_PROFILE`, while clearing and forcing only its listener, backend, origin, and database settings. Neither launcher prints environment values. Web forces `DATABASE_URL=file:/tmp/growdesk-mcp-web-disabled.sqlite`; shared mode enables the Go backend and rejects legacy Prisma use, while the dummy file protects against accidental fallback. `PrivateTmp=true` keeps that sentinel in the service's private temporary directory.

Both units run as the existing `ubuntu` account. The Nginx fragment pins forwarded host and scheme to `baby.zwang.fun` / HTTPS instead of trusting a caller-supplied Host header. It contains 13 exact locations: `/mcp`, `/api/mcp`, four `/oauth/*` endpoints, four `/api/oauth/*` endpoints, and the three OAuth discovery paths. It also contains one prefix location for `/_mcp-assets/_next/static/`; `proxy_pass` maps that prefix to `/_next/static/` on Next. The final Web bundle must emit asset URLs with the `/_mcp-assets` prefix. The dedicated MCP Web candidate reports this prefix; verify the built HTML before adding the include.

Install copies, if separately authorized, target these paths:

| Template | Installation target |
| --- | --- |
| `growdesk-mcp-api.service` | `/etc/systemd/system/growdesk-mcp-api.service` |
| `growdesk-mcp-web.service` | `/etc/systemd/system/growdesk-mcp-web.service` |
| `nginx-mcp.locations.conf` | `/etc/nginx/snippets/growdesk-mcp-20261020.locations.conf` |
| launchers | `/home/ubuntu/growdesk/mcp-releases/20261020/launchers/` |

The release tree is expected at `/home/ubuntu/growdesk/mcp-releases/20261020`, with `api/growdesk-api` and `web/standalone/server.js`. The web standalone tree must include its `.next/static` output and cache directory. Keep the release readable by the service accounts; the Web unit allows writes only to its standalone `.next/cache` path.

Before including the Nginx fragment, confirm that the existing TLS `server` block for `baby.zwang.fun` has no duplicate exact locations for these paths. Add only this line inside that block:

```nginx
include /etc/nginx/snippets/growdesk-mcp-20261020.locations.conf;
```

The fragment leaves the existing default/main route in place. It sets a 1 MiB body limit, disables request/response buffering and proxy cache on MCP/OAuth locations, and uses `no-store` for dynamic MCP/OAuth responses. Only the explicit static asset prefix receives a prefix rewrite.

Rollback is reversible: remove only the include line from the existing TLS server block, validate and reload Nginx, then stop the two new services. The existing Web/API services and their listeners are not part of this rollback.

```sh
nginx -t && systemctl reload nginx
systemctl disable --now growdesk-mcp-web.service
systemctl disable --now growdesk-mcp-api.service
```

## Independent risk review

- No deployment, `sudo`, Nginx reload, service start, or production database connection was performed.
- The Go API receives both systemd environment files in the recorded order; its launcher strips stale host/port/environment/public-origin names and forces production mode, `127.0.0.1:3092`, and `https://baby.zwang.fun`.
- The Web launcher preserves other Web feature configuration, including `TAVILY_API_KEY` and `LLM_PROFILE`, while forcing Go at `http://127.0.0.1:3092`, `127.0.0.1:3091`, the public origin, and a private dummy SQLite path.
- No bearer/API path is exposed through a wildcard Nginx location. The Go listener itself is loopback-only.
- The remaining install-time checks are duplicate-location review and confirmation that the exact release bundle's HTML references `/_mcp-assets/_next/static/`.
