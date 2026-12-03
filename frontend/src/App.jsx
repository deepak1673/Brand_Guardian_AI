import { useState } from "react";

const SEVERITY_CLASS = {
  CRITICAL: "sev-critical",
  HIGH: "sev-high",
  MEDIUM: "sev-medium",
  LOW: "sev-low",
};

// Set VITE_API_URL at build time to the backend's public URL; locally the dev proxy is used
const API_URL = import.meta.env.VITE_API_URL || "/api";
const POLL_MS = 5000;
const MAX_UPLOAD_MB = 100;
// YouTube blocks downloads from cloud servers, so links are offered only in local development
const ALLOW_LINKS = import.meta.env.DEV;

async function request(path, options) {
  const res = await fetch(`${API_URL}${path}`, options);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(
      typeof data.detail === "string" ? data.detail : `Request failed (${res.status})`
    );
  }
  return data;
}

export default function App() {
  const [videoUrl, setVideoUrl] = useState("");
  const [file, setFile] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [result, setResult] = useState(null);

  async function runAudit(e) {
    e.preventDefault();
    const link = ALLOW_LINKS ? videoUrl.trim() : "";
    if (!file && !link) return;
    if (file && file.size > MAX_UPLOAD_MB * 1024 * 1024) {
      setError(`The file is larger than ${MAX_UPLOAD_MB} MB.`);
      return;
    }
    setLoading(true);
    setError(null);
    setResult(null);
    try {
      let job = file
        ? await request("/audit/upload", {
            method: "POST",
            headers: { "Content-Type": file.type || "application/octet-stream" },
            body: file,
          })
        : await request("/audit", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ video_url: link }),
          });
      let failures = 0;
      while (job.state === "queued" || job.state === "running") {
        await new Promise((resolve) => setTimeout(resolve, POLL_MS));
        try {
          job = await request(`/audit/${job.job_id}`);
          failures = 0;
        } catch (err) {
          // Tolerate brief network blips while the audit keeps running
          if (++failures >= 5) throw err;
        }
      }
      if (job.state === "error") throw new Error(job.error);
      setResult(job.result);
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  }

  const passed = result?.status === "PASS";

  return (
    <>
    <div className="bg" aria-hidden="true">
      <span className="blob b1" /><span className="blob b2" /><span className="blob b3" />
    </div>
    <main className="container">
      <header>
        <div className="logo">🛡️</div>
        <h1>Brand Guardian AI</h1>
        <p className="subtitle">Audit a video against brand compliance rules.</p>
      </header>

      <form onSubmit={runAudit} className="card form">
        <label htmlFor="file">Video file (up to {MAX_UPLOAD_MB} MB and 10 minutes)</label>
        <div className="row">
          <input
            id="file"
            type="file"
            accept="video/*,.mkv"
            onChange={(e) => setFile(e.target.files[0] || null)}
            disabled={loading}
          />
          <button type="submit" disabled={loading || !(file || (ALLOW_LINKS && videoUrl.trim()))}>
            {loading ? "Auditing…" : "Run Audit"}
          </button>
        </div>
        {ALLOW_LINKS && (
          <>
            <label htmlFor="url">Or a YouTube URL (local development only)</label>
            <div className="row">
              <input
                id="url"
                type="url"
                placeholder="https://youtu.be/..."
                value={videoUrl}
                onChange={(e) => setVideoUrl(e.target.value)}
                disabled={loading || !!file}
              />
            </div>
          </>
        )}
        {loading && (
          <div className="scanner">
            <div className="steps">
              <span><i className="dot" />Uploading</span>
              <span><i className="dot" />Indexing</span>
              <span><i className="dot" />Checking rules</span>
              <span><i className="dot" />Generating report</span>
            </div>
            <p className="hint">Scanning your video — this can take a few minutes.</p>
          </div>
        )}
      </form>

      {error && <div className="card error">⚠️ {error}</div>}

      {result && (
        <section className="card">
          <div className="result-head">
            <div>
              <div className="meta">Video ID: {result.video_id}</div>
              <div className="meta">Session: {result.session_id}</div>
            </div>
            <span className={`badge ${passed ? "pass" : "fail"}`}>{result.status}</span>
          </div>

          <h2>Violations Detected</h2>
          {result.compliance_results?.length ? (
            <ul className="issues">
              {result.compliance_results.map((issue, i) => (
                <li
                  key={i}
                  className={`l-${(issue.severity || "").toLowerCase()}`}
                  style={{ animationDelay: `${i * 90}ms` }}
                >
                  <span className={`sev ${SEVERITY_CLASS[issue.severity?.toUpperCase()] || ""}`}>
                    {issue.severity}
                  </span>
                  <strong>{issue.category}</strong>
                  <p>{issue.description}</p>
                </li>
              ))}
            </ul>
          ) : (
            <p className="ok">No violations found.</p>
          )}

          <h2>Final Summary</h2>
          <p className="report">{result.final_report}</p>
        </section>
      )}
    </main>
    </>
  );
}
