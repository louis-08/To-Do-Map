"use client";

import { useEffect, useState } from "react";
import { useI18n } from "@/lib/i18n";
import { backendOrigin, defaultMcpUrl, metadataUrl, resourceFromMetadata } from "@/lib/mcp";

type Status = "checking" | "online" | "offline";
type ClientKey = "claude" | "other";

// Settings card: shows the MCP endpoint URL, whether it is reachable, and how
// to connect an AI client. Connecting needs no token here: the client runs
// the OAuth flow and the user signs in with this same Clerk account.
export default function McpServerInfo() {
  const { t } = useI18n();
  const [status, setStatus] = useState<Status>("checking");
  const [mcpUrl, setMcpUrl] = useState("");
  const [copied, setCopied] = useState(false);
  const [open, setOpen] = useState<ClientKey | null>("claude");

  useEffect(() => {
    const origin = backendOrigin(process.env.NEXT_PUBLIC_API_URL, window.location.origin);
    setMcpUrl(defaultMcpUrl(origin));
    let active = true;
    fetch(metadataUrl(origin), { cache: "no-store" })
      .then((res) => (res.ok ? res.json() : null))
      .then((body) => {
        if (!active) return;
        const resource = resourceFromMetadata(body);
        if (resource) setMcpUrl(resource);
        setStatus(resource ? "online" : "offline");
      })
      .catch(() => {
        if (active) setStatus("offline");
      });
    return () => {
      active = false;
    };
  }, []);

  async function copyUrl() {
    try {
      await navigator.clipboard.writeText(mcpUrl);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      // Clipboard unavailable: the URL stays selectable.
    }
  }

  const clients: { key: ClientKey; title: string; steps: string[] }[] = [
    { key: "claude", title: t.mcpClaudeTitle, steps: [t.mcpClaudeStep1, t.mcpClaudeStep2, t.mcpClaudeStep3, t.mcpClaudeStep4] },
    { key: "other", title: t.mcpOtherTitle, steps: [t.mcpOtherStep1, t.mcpOtherStep2, t.mcpOtherStep3] },
  ];
  const label = status === "online" ? t.mcpOnline : status === "offline" ? t.mcpOffline : t.mcpChecking;

  return (
    <section className="tab-card">
      <div className="tab-card-title">{t.aiIntegration}</div>
      <div className="mcp-status">
        <span className={"mcp-dot " + status} aria-hidden />
        <span className="set-row-label">{label}</span>
      </div>
      <div className="set-row-sub" style={{ marginBottom: 12 }}>
        {status === "offline" ? t.mcpOfflineMsg : t.mcpIntro}
      </div>
      <div className="mcp-url-row">
        <code className="mcp-url">{mcpUrl}</code>
        <button className="btn-ghost" onClick={copyUrl} disabled={!mcpUrl}>
          {copied ? t.copied : t.copy}
        </button>
      </div>
      <div className="mcp-clients">
        {clients.map((c) => {
          const isOpen = open === c.key;
          return (
            <div key={c.key} className="mcp-client">
              <button
                type="button"
                className="mcp-client-head"
                aria-expanded={isOpen}
                onClick={() => setOpen(isOpen ? null : c.key)}
              >
                <span>{c.title}</span>
                <span aria-hidden className="mcp-client-toggle">{isOpen ? "−" : "+"}</span>
              </button>
              {isOpen && (
                <ol className="mcp-steps">
                  {c.steps.map((step) => (
                    <li key={step}>{step}</li>
                  ))}
                </ol>
              )}
            </div>
          );
        })}
      </div>
      <div className="set-row-sub" style={{ marginTop: 12 }}>{t.mcpCapabilities}</div>
    </section>
  );
}
