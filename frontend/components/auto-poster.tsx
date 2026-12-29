"use client";

import {
  Activity,
  AlertTriangle,
  ArrowDown,
  ArrowUp,
  CalendarDays,
  Check,
  Clock3,
  CloudUpload,
  History,
  ImagePlus,
  Instagram,
  LayoutDashboard,
  LoaderCircle,
  LogOut,
  Pause,
  Play,
  RefreshCw,
  Settings2,
  Trash2,
  Upload,
  X,
} from "lucide-react";
import { useEffect, useState, type FormEvent, type ReactNode } from "react";
import { apiRequest } from "@/lib/api";
import { clearStoredSession, getStoredSession, saveStoredSession, type AuthSession } from "@/lib/auth";

type Mode = "dashboard" | "settings" | "history";
type Post = {
  id: string;
  image_url: string;
  caption: string;
  scheduled_at: string;
  status: "pending" | "scheduled" | "publishing" | "published" | "failed";
  instagram_media_id: string | null;
  published_at: string | null;
  error_details: string | null;
  retry_blocked: boolean;
  attempt_count: number;
};
type AppSettings = {
  enabled: boolean;
  total_posts: number;
  frequency: "daily" | "custom";
  interval_days: number;
  publishing_time: string;
  first_date: string;
  end_date: string | null;
  published_count: number;
};
type DashboardData = {
  uploaded_count: number;
  published_count: number;
  pending_count: number;
  failed_count: number;
  remaining_count: number;
  next_scheduled_at: string | null;
  automation_enabled: boolean;
  settings: AppSettings;
  instagram_account: { username: string; token_expires_at: string | null } | null;
};
type DraftImage = { file: File; caption: string; preview: string };

const apiUrl = process.env.NEXT_PUBLIC_API_URL ?? "";

function formatDate(value: string | null | undefined, options?: Intl.DateTimeFormatOptions) {
  if (!value) return "Not scheduled";
  return new Intl.DateTimeFormat("en-PK", {
    dateStyle: "medium",
    timeStyle: "short",
    timeZone: "Asia/Karachi",
    ...options,
  }).format(new Date(value));
}

function Status({ value }: { value: Post["status"] }) {
  const icon = value === "published" ? <Check size={13} /> : value === "failed" ? <AlertTriangle size={13} /> : value === "publishing" ? <LoaderCircle className="spin" size={13} /> : <Clock3 size={13} />;
  return <span className={`status status-${value}`}>{icon}{value}</span>;
}

export default function AutoPoster({ mode }: { mode: Mode }) {
  const [session, setSession] = useState<AuthSession | null>(null);
  const [authLoading, setAuthLoading] = useState(true);
  const [authMessage, setAuthMessage] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [creatingAccount, setCreatingAccount] = useState(false);
  const [dashboard, setDashboard] = useState<DashboardData | null>(null);
  const [posts, setPosts] = useState<Post[]>([]);
  const [draftSettings, setDraftSettings] = useState<AppSettings | null>(null);
  const [selected, setSelected] = useState<DraftImage[]>([]);
  const [uploadProgress, setUploadProgress] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");

  useEffect(() => {
    setSession(getStoredSession());
    setAuthLoading(false);
  }, []);

  useEffect(() => {
    if (!session) {
      setDashboard(null);
      setPosts([]);
      return;
    }
    void refreshData();
  }, [session]);

  async function refreshData() {
    if (!session) return;
    try {
      const [dashboardData, postData] = await Promise.all([
        apiRequest<DashboardData>("/api/dashboard", session.access_token),
        apiRequest<Post[]>("/api/posts", session.access_token),
      ]);
      setDashboard(dashboardData);
      setPosts(postData);
      setDraftSettings({
        ...dashboardData.settings,
        publishing_time: dashboardData.settings.publishing_time.slice(0, 5),
        end_date: dashboardData.settings.end_date ?? "",
      });
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Could not load your dashboard");
    }
  }

  async function signIn(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setAuthMessage("");
    try {
      const response = await fetch(`${apiUrl}/api/auth/${creatingAccount ? "register" : "login"}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email, password }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || "Could not sign in");
      saveStoredSession(result as AuthSession);
      setSession(result as AuthSession);
    } catch (error) {
      setAuthMessage(error instanceof Error ? error.message : "Could not sign in");
    } finally {
      setBusy(false);
    }
  }

  function signOut() {
    clearStoredSession();
    setSession(null);
  }

  function updateDraft<K extends keyof AppSettings>(key: K, value: AppSettings[K]) {
    setDraftSettings((current) => current ? { ...current, [key]: value } : current);
  }

  async function saveSettings(next?: AppSettings) {
    if (!session || !(next ?? draftSettings)) return;
    setBusy(true);
    setNotice("");
    try {
      await apiRequest("/api/settings", session.access_token, {
        method: "PATCH",
        body: JSON.stringify({
          ...(next ?? draftSettings),
          end_date: (next ?? draftSettings)?.end_date || null,
        }),
      });
      await refreshData();
      setNotice("Publishing settings saved");
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Settings could not be saved");
    } finally {
      setBusy(false);
    }
  }

  async function toggleAutomation() {
    if (!draftSettings) return;
    const next = { ...draftSettings, enabled: !draftSettings.enabled };
    setDraftSettings(next);
    await saveSettings(next);
  }

  function chooseImages(files: FileList | null) {
    if (!files) return;
    const accepted = Array.from(files).filter((file) => ["image/jpeg", "image/png"].includes(file.type));
    if (accepted.length !== files.length) setNotice("Only JPG, JPEG, and PNG images are supported");
    setSelected((current) => [
      ...current,
      ...accepted.map((file) => ({ file, caption: "", preview: URL.createObjectURL(file) })),
    ]);
  }

  async function uploadImages() {
    if (!session || selected.length === 0) return;
    setBusy(true);
    setUploadProgress(0);
    setNotice("");
    const totalCount = selected.length;
    const totalBytes = selected.reduce((total, item) => total + item.file.size, 0);
    let completedCount = 0;
    let completedBytes = 0;
    try {
      for (let offset = 0; offset < totalCount; offset += 5) {
        const batch = selected.slice(offset, offset + 5);
        const batchBytes = batch.reduce((total, item) => total + item.file.size, 0);
        const form = new FormData();
        batch.forEach((item) => form.append("files", item.file));
        form.append("captions", JSON.stringify(batch.map((item) => item.caption)));
        await new Promise<void>((resolve, reject) => {
          const request = new XMLHttpRequest();
          request.open("POST", `${apiUrl}/api/posts/upload`);
          request.setRequestHeader("Authorization", `Bearer ${session.access_token}`);
          request.upload.onprogress = (event) => {
            if (event.lengthComputable) {
              const batchProgress = event.loaded / event.total;
              setUploadProgress(Math.min(99, Math.round(((completedBytes + batchProgress * batchBytes) / totalBytes) * 100)));
            }
          };
          request.onload = () => {
            if (request.status >= 200 && request.status < 300) resolve();
            else {
              let message = `Upload failed (${request.status})`;
              try { message = JSON.parse(request.responseText).detail || message; } catch { /* retain generic message */ }
              reject(new Error(message));
            }
          };
          request.onerror = () => reject(new Error("Network error while uploading images"));
          request.send(form);
        });
        completedCount += batch.length;
        completedBytes += batchBytes;
        batch.forEach((item) => URL.revokeObjectURL(item.preview));
        setSelected((current) => current.filter((item) => !batch.includes(item)));
      }
      setUploadProgress(100);
      setNotice(`${completedCount} image${completedCount === 1 ? "" : "s"} added to the queue`);
      await refreshData();
    } catch (error) {
      const detail = error instanceof Error ? error.message : "Upload failed";
      setNotice(completedCount ? `${completedCount} uploaded; remaining images kept for retry. ${detail}` : detail);
      if (completedCount) await refreshData();
    } finally {
      setBusy(false);
      setUploadProgress(null);
    }
  }

  async function updateCaption(post: Post, caption: string) {
    if (!session || caption === post.caption) return;
    try {
      const updated = await apiRequest<Post>(`/api/posts/${post.id}`, session.access_token, {
        method: "PATCH",
        body: JSON.stringify({ caption }),
      });
      setPosts((current) => current.map((item) => item.id === post.id ? updated : item));
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Caption could not be saved");
    }
  }

  async function movePost(index: number, offset: number) {
    if (!session) return;
    const active = posts.filter((post) => post.status !== "published");
    const target = index + offset;
    if (target < 0 || target >= active.length) return;
    [active[index], active[target]] = [active[target], active[index]];
    const reordered = [...posts.filter((post) => post.status === "published"), ...active];
    setPosts(reordered);
    try {
      const result = await apiRequest<Post[]>("/api/posts/order", session.access_token, {
        method: "PUT",
        body: JSON.stringify({ post_ids: reordered.map((post) => post.id) }),
      });
      setPosts(result);
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Queue order could not be saved");
      await refreshData();
    }
  }

  async function deletePost(post: Post) {
    if (!session) return;
    try {
      await apiRequest(`/api/posts/${post.id}`, session.access_token, { method: "DELETE" });
      await refreshData();
      setNotice("Image removed from the queue");
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Image could not be removed");
    }
  }

  async function retryPost(post: Post) {
    if (!session) return;
    try {
      await apiRequest(`/api/posts/${post.id}/retry`, session.access_token, { method: "POST" });
      await refreshData();
      setNotice("Post returned to the publishing queue");
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Post could not be retried safely");
    }
  }

  async function connectInstagram() {
    if (!session) return;
    try {
      const result = await apiRequest<{ authorization_url: string }>("/api/instagram/connect", session.access_token);
      window.location.assign(result.authorization_url);
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Could not start Instagram connection");
    }
  }

  async function setSignInMode() {
    setCreatingAccount((value) => !value);
    setAuthMessage("");
  }

  if (authLoading) return <div className="boot-screen"><span className="brand-mark">MJ</span><LoaderCircle className="spin" /></div>;

  if (!session) {
    return (
      <main className="auth-screen">
        <section className="auth-panel">
          <div className="brand-lockup"><span className="brand-mark">MJ</span><span>AutoPoster</span></div>
          <div className="auth-copy"><span className="eyebrow">PRIVATE PUBLISHING WORKSPACE</span><h1>Make the next post<br />the easy part.</h1><p>Plan a queue once. Your cloud scheduler handles the daily routine.</p></div>
          <form className="auth-form" onSubmit={signIn}>
            <label>Email address<input required type="email" autoComplete="email" value={email} onChange={(event) => setEmail(event.target.value)} /></label>
            <label>Password<input required minLength={12} type="password" autoComplete={creatingAccount ? "new-password" : "current-password"} value={password} onChange={(event) => setPassword(event.target.value)} /></label>
            {authMessage && <p className="form-message">{authMessage}</p>}
            <button className="button button-primary button-wide" disabled={busy}>{busy ? <LoaderCircle className="spin" size={16} /> : null}{creatingAccount ? "Create account" : "Sign in"}</button>
            <button type="button" className="text-button" onClick={setSignInMode}>{creatingAccount ? "Already have an account? Sign in" : "Create your private account"}</button>
          </form>
          <p className="auth-foot">Your Instagram password is never requested or stored.</p>
        </section>
        <div className="auth-aside"><div className="aside-orbit orbit-one"/><div className="aside-orbit orbit-two"/><div className="aside-note"><span className="aside-dot"/><span>One considered post.<br />Every day at 08:00 PKT.</span></div><div className="aside-date">KARACHI · UTC+05</div></div>
      </main>
    );
  }

  const title = mode === "history" ? "Publishing history" : mode === "settings" ? "Publishing settings" : "Your publishing desk";
  const nonPublished = posts.filter((post) => post.status !== "published");
  const imageDrafts = selected.map((item, index) => (
    <article className="draft-row" key={`${item.file.name}-${index}`}>
      <img src={item.preview} alt="Selected upload preview" />
      <div className="draft-fields"><span className="file-name">{item.file.name}</span><textarea aria-label={`Caption for ${item.file.name}`} maxLength={2200} placeholder="Write a caption for this image" value={item.caption} onChange={(event) => setSelected((current) => current.map((draft, itemIndex) => itemIndex === index ? { ...draft, caption: event.target.value } : draft))} /><span className="char-count">{item.caption.length}/2,200</span></div>
      <button className="icon-button danger-icon" title="Remove image" aria-label="Remove image" onClick={() => { URL.revokeObjectURL(item.preview); setSelected((current) => current.filter((_, itemIndex) => itemIndex !== index)); }}><X size={16} /></button>
    </article>
  ));

  return (
    <div className="app-frame">
      <aside className="sidebar">
        <a className="brand-lockup" href="/"><span className="brand-mark">MJ</span><span>AutoPoster</span></a>
        <span className="nav-label">WORKSPACE</span>
        <nav className="main-nav">
          <a className={mode === "dashboard" ? "nav-link active" : "nav-link"} href="/" title="Overview"><LayoutDashboard size={17} />Overview</a>
          <a className={mode === "settings" ? "nav-link active" : "nav-link"} href="/settings" title="Publishing settings"><Settings2 size={17} />Publishing settings</a>
          <a className={mode === "history" ? "nav-link active" : "nav-link"} href="/history" title="History"><History size={17} />History <span className="nav-count">{dashboard?.published_count ?? 0}</span></a>
        </nav>
        <div className="sidebar-bottom">
          <div className="sidebar-status"><span className={dashboard?.instagram_account ? "online-indicator" : "offline-indicator"} /><span>{dashboard?.instagram_account ? `@${dashboard.instagram_account.username}` : "Instagram not connected"}</span></div>
          <button className="nav-link signout-link" onClick={signOut}><LogOut size={17} />Sign out</button>
          <span className="sidebar-foot">MJ AUTOPOSTER <span>·</span> 1.0</span>
        </div>
      </aside>

      <main className="main-area">
        <header className="topbar">
          <div><div className="breadcrumb">WORKSPACE <span>/</span> {mode.toUpperCase()}</div><h1>{title}</h1></div>
          <div className="topbar-actions">
            {dashboard?.instagram_account ? <span className="connected-chip"><span className="online-indicator" />Connected</span> : <button className="button button-outline connect-button" onClick={connectInstagram}><Instagram size={16} />Connect Instagram</button>}
            <button className="icon-button refresh-button" title="Refresh data" aria-label="Refresh data" onClick={() => void refreshData()}><RefreshCw size={16} /></button>
          </div>
        </header>

        {notice && <div className="notice-bar" role="status"><span>{notice}</span><button className="icon-button" aria-label="Dismiss message" onClick={() => setNotice("")}><X size={15} /></button></div>}

        {dashboard && (
          <>
            <section className="metrics-grid" aria-label="Publishing totals">
              <Metric icon={<ImagePlus size={17} />} label="Images uploaded" value={dashboard.uploaded_count} accent="mint" detail="Across your full queue" />
              <Metric icon={<Check size={17} />} label="Published" value={dashboard.published_count} accent="blue" detail="Confirmed by Instagram" />
              <Metric icon={<Clock3 size={17} />} label="Posts remaining" value={dashboard.remaining_count} accent="gold" detail={`of ${dashboard.settings.total_posts} configured`} />
              <Metric icon={<AlertTriangle size={17} />} label="Needs attention" value={dashboard.failed_count} accent="rose" detail="Failed or blocked posts" />
            </section>

            <section className="status-strip">
              <div className="status-strip-main"><div className="status-symbol"><Activity size={18} /></div><div><span className="section-kicker">AUTOMATION</span><strong>{dashboard.automation_enabled ? "Daily publishing is on" : "Publishing is paused"}</strong><span className="strip-subtitle">{dashboard.automation_enabled ? `Next post · ${formatDate(dashboard.next_scheduled_at)}` : "Your queue stays safe until you resume"}</span></div></div>
              <button className={dashboard.automation_enabled ? "button button-pause" : "button button-primary"} onClick={() => void toggleAutomation()} disabled={busy || !draftSettings || (dashboard.remaining_count === 0 && !dashboard.automation_enabled)}>{dashboard.automation_enabled ? <><Pause size={15} />Pause</> : <><Play size={15} />Resume</>}</button>
            </section>

            {mode === "dashboard" && (
              <div className="content-grid">
                <div className="primary-column">
                  <section className="section-block upload-section">
                    <div className="section-heading"><div><span className="section-kicker">BUILD YOUR QUEUE</span><h2>Bulk image upload</h2></div><span className="quiet-count">JPG · PNG · JPEG</span></div>
                    <label className="dropzone" onDragOver={(event) => event.preventDefault()} onDrop={(event) => { event.preventDefault(); chooseImages(event.dataTransfer.files); }}><input type="file" accept="image/jpeg,image/png" multiple onChange={(event) => chooseImages(event.target.files)} /><span className="upload-icon"><CloudUpload size={20} /></span><span className="drop-title">Drop images here or <u>browse files</u></span><span className="drop-hint">Each image gets its own caption. Nothing publishes on upload.</span></label>
                    {selected.length > 0 && <div className="draft-list"><div className="draft-list-head"><span>{selected.length} selected</span><button className="text-button" onClick={() => { selected.forEach((item) => URL.revokeObjectURL(item.preview)); setSelected([]); }}>Clear all</button></div>{imageDrafts}<div className="upload-footer">{uploadProgress !== null && <div className="progress-wrap"><div className="progress-label"><span>Uploading images</span><span>{uploadProgress}%</span></div><div className="progress-track"><span style={{ width: `${uploadProgress}%` }} /></div></div>}<button className="button button-primary" onClick={() => void uploadImages()} disabled={busy}><Upload size={15} />{busy ? "Uploading..." : `Add ${selected.length} to queue`}</button></div></div>}
                  </section>

                  <section className="section-block queue-section">
                    <div className="section-heading"><div><span className="section-kicker">UP NEXT</span><h2>Publishing queue <span className="heading-count">{nonPublished.length}</span></h2></div><a className="subtle-link" href="/history">View history <span>→</span></a></div>
                    {nonPublished.length === 0 ? <div className="empty-state"><div className="empty-icon"><ImagePlus size={20} /></div><strong>Your queue is clear</strong><span>Add images above and set a publishing quantity to begin.</span></div> : <div className="queue-list">{nonPublished.map((post, index) => <article className="queue-row" key={post.id}><img className="queue-thumb" src={post.image_url} alt="Queued post" /><div className="queue-body"><div className="queue-meta"><Status value={post.status} /><span>{formatDate(post.scheduled_at)}</span></div><textarea aria-label="Edit post caption" maxLength={2200} defaultValue={post.caption} onBlur={(event) => void updateCaption(post, event.target.value)} /><div className="queue-bottom"><span>{post.caption.length}/2,200 characters</span>{post.error_details && <span className="error-inline" title={post.error_details}><AlertTriangle size={13} />{post.error_details}</span>}</div></div><div className="queue-tools"><button className="icon-button" title="Move up" aria-label="Move up" onClick={() => void movePost(index, -1)}><ArrowUp size={15} /></button><button className="icon-button" title="Move down" aria-label="Move down" onClick={() => void movePost(index, 1)}><ArrowDown size={15} /></button>{post.status === "failed" && !post.retry_blocked ? <button className="icon-button retry-icon" title="Retry post" aria-label="Retry post" onClick={() => void retryPost(post)}><RefreshCw size={15} /></button> : <button className="icon-button danger-icon" title="Delete image" aria-label="Delete image" onClick={() => void deletePost(post)}><Trash2 size={15} /></button>}</div></article>)}</div>}
                  </section>
                </div>

                <aside className="secondary-column"><SettingsCard settings={draftSettings} uploadedCount={dashboard.uploaded_count} busy={busy} onChange={updateDraft} onSave={() => void saveSettings()} onConnect={connectInstagram} connected={Boolean(dashboard.instagram_account)} /></aside>
              </div>
            )}

            {mode === "settings" && <section className="settings-page"><SettingsCard large settings={draftSettings} uploadedCount={dashboard.uploaded_count} busy={busy} onChange={updateDraft} onSave={() => void saveSettings()} onConnect={connectInstagram} connected={Boolean(dashboard.instagram_account)} /><div className="settings-note"><Clock3 size={17} /><div><strong>Cloud scheduling</strong><span>Render runs the scheduler independently of this website and your computer. All schedule times use Asia/Karachi.</span></div></div></section>}

            {mode === "history" && <section className="section-block history-section"><div className="section-heading"><div><span className="section-kicker">AUDIT TRAIL</span><h2>All posts <span className="heading-count">{posts.length}</span></h2></div><span className="quiet-count">Most recent at top</span></div>{posts.length === 0 ? <div className="empty-state"><div className="empty-icon"><History size={19} /></div><strong>No publishing activity yet</strong><span>Uploaded posts and their results will appear here.</span></div> : <div className="history-list">{[...posts].reverse().map((post) => <article className="history-row" key={post.id}><img className="history-thumb" src={post.image_url} alt="Published post" /><div className="history-body"><div className="history-top"><Status value={post.status} /><span>{post.status === "published" ? formatDate(post.published_at) : formatDate(post.scheduled_at)}</span></div><p>{post.caption || <span className="muted">No caption</span>}</p>{post.instagram_media_id && <span className="media-id">Instagram media ID · {post.instagram_media_id}</span>}{post.error_details && <span className="history-error"><AlertTriangle size={14} />{post.error_details}</span>}</div>{post.status === "failed" && <button className="button button-outline retry-button" onClick={() => void retryPost(post)} disabled={post.retry_blocked}><RefreshCw size={14} />{post.retry_blocked ? "Check Instagram" : "Retry"}</button>}</article>)}</div>}</section>}
          </>
        )}

        {!dashboard && <div className="loading-panel"><LoaderCircle className="spin" /><span>Loading publishing workspace</span></div>}
        <footer className="page-footer"><span>PRIVATE WORKSPACE</span><span>All schedule times shown in Pakistan Standard Time</span></footer>
      </main>
    </div>
  );
}

function Metric({ icon, label, value, accent, detail }: { icon: ReactNode; label: string; value: number; accent: string; detail: string }) {
  return <article className="metric-card"><span className={`metric-icon ${accent}`}>{icon}</span><span className="metric-label">{label}</span><strong>{value.toLocaleString()}</strong><span className="metric-detail">{detail}</span></article>;
}

function SettingsCard({
  settings,
  uploadedCount,
  busy,
  onChange,
  onSave,
  onConnect,
  connected,
  large = false,
}: {
  settings: AppSettings | null;
  uploadedCount: number;
  busy: boolean;
  onChange: <K extends keyof AppSettings>(key: K, value: AppSettings[K]) => void;
  onSave: () => void;
  onConnect: () => void;
  connected: boolean;
  large?: boolean;
}) {
  if (!settings) return <div className="settings-card skeleton" />;
  return (
    <section className={`section-block settings-card ${large ? "settings-card-large" : ""}`}>
      <div className="section-heading"><div><span className="section-kicker">CONTROL ROOM</span><h2>Publishing settings</h2></div><Settings2 size={17} className="heading-icon" /></div>
      <div className="account-connect-row"><div className="account-connect-icon"><Instagram size={17} /></div><div className="account-connect-copy"><strong>{connected ? "Instagram Business" : "Connect an account"}</strong><span>{connected ? "Official Meta Graph API" : "Business accounts only"}</span></div>{connected ? <span className="mini-connected"><Check size={13} /></span> : <button className="icon-button connect-icon" title="Connect Instagram" aria-label="Connect Instagram" onClick={onConnect}><Instagram size={16} /></button>}</div>
      <label className="field-label">Total posts to publish<span className="field-hint">Choose a cap, not your upload count</span><input type="number" min="0" step="1" value={settings.total_posts} onChange={(event) => onChange("total_posts", Math.max(0, Number(event.target.value)))} /></label>
      <div className="quantity-summary"><div><span>Images uploaded</span><strong>{uploadedCount.toLocaleString()}</strong></div><div><span>Posts remaining</span><strong>{Math.max(0, settings.total_posts - settings.published_count).toLocaleString()}</strong></div></div>
      <label className="field-label">Publishing frequency<select value={settings.frequency} onChange={(event) => onChange("frequency", event.target.value as AppSettings["frequency"])}><option value="daily">One post every day</option><option value="custom">Custom interval</option></select></label>
      {settings.frequency === "custom" && <label className="field-label">Interval in days<input type="number" min="1" max="365" value={settings.interval_days} onChange={(event) => onChange("interval_days", Math.max(1, Number(event.target.value)))} /></label>}
      <div className="field-two"><label className="field-label">Daily time<span className="field-hint">Pakistan Standard Time</span><input type="time" value={settings.publishing_time} onChange={(event) => onChange("publishing_time", event.target.value)} /></label><label className="field-label">First publish date<input type="date" value={settings.first_date} onChange={(event) => onChange("first_date", event.target.value)} /></label></div>
      <label className="field-label">End date <span className="optional-label">OPTIONAL</span><input type="date" value={settings.end_date ?? ""} onChange={(event) => onChange("end_date", event.target.value || null)} /></label>
      <label className="toggle-row"><span className="toggle-copy"><strong>Automation</strong><span>Pause automatically at your cap</span></span><input className="switch-input" type="checkbox" checked={settings.enabled} onChange={(event) => onChange("enabled", event.target.checked)} /><span className="switch-visual" /></label>
      <button className="button button-primary button-wide" onClick={onSave} disabled={busy}>{busy ? <LoaderCircle className="spin" size={15} /> : <Check size={15} />}Save publishing plan</button>
      <div className="settings-foot"><CalendarDays size={14} /><span>Times are stored and scheduled in Asia/Karachi.</span></div>
    </section>
  );
}