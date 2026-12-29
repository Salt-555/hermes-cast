// Cast — Hermes-native characters, props, settings, and ComfyUI jobs.
// Plain uncompiled ESM; use jsx/jsxs with children under the props object.
import {
  host, ROUTES_AREA, SIDEBAR_NAV_AREA, PALETTE_AREA,
  Button, Input, Textarea, Checkbox,
  Select, SelectTrigger, SelectValue, SelectContent, SelectItem,
  Dialog, DialogContent, DialogHeader, DialogTitle,
  useQuery, useQueryClient, useValue,
} from "@hermes/plugin-sdk";
import { jsx as jsxN, jsxs as jsxsN } from "react/jsx-runtime";
import { useCallback, useEffect, useState } from "react";

const ROUTE = "/cast";
const WORKFLOW_DEFAULTS = {
  h3_image: { width: 2656, height: 1504, frames: 1 },
  h3_image_edit: { width: 0, height: 0, frames: 1 },
  h3_video: { width: 1344, height: 768, frames: 124 },
};

const CSS = `
.cast-root { padding: 18px; color: var(--ui-text-primary, var(--foreground)); font: 13px/1.45 var(--ui-font, sans-serif); }
.cast-root * { box-sizing: border-box; }
.cast-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 14px; }
.cast-title { margin: 0; font-size: 22px; font-weight: 650; }
.cast-sub { margin: 3px 0 0; color: var(--ui-text-secondary, var(--muted-foreground)); }
.cast-tabs { display: flex; flex-wrap: wrap; gap: 5px; margin: 12px 0; }
.cast-card { border: 1px solid var(--ui-stroke-secondary, var(--border)); border-radius: 9px; padding: 12px; margin: 9px 0; background: var(--ui-surface-background, var(--card)); }
.cast-card h3 { margin: 0 0 5px; font-size: 15px; }
.cast-card p { margin: 4px 0; }
.cast-muted { color: var(--ui-text-secondary, var(--muted-foreground)); }
.cast-tiny { font-size: 11px; }
.cast-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 9px; }
.cast-field { display: flex; flex-direction: column; gap: 4px; color: var(--ui-text-secondary, var(--muted-foreground)); font-size: 11px; }
.cast-row { display: flex; flex-wrap: wrap; align-items: end; gap: 8px; }
.cast-row > * { min-width: 0; }
.cast-actions { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 9px; }
.cast-ref-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(140px, 1fr)); gap: 10px; margin: 10px 0; }
.cast-ref { min-width: 0; }
.cast-ref-thumb { display: block; width: 100%; height: 140px; padding: 0; overflow: hidden; cursor: zoom-in; }
.cast-ref-thumb:disabled { cursor: default; opacity: 1; }
.cast-ref-img { display: block; width: 100%; height: 100%; object-fit: cover; }
.cast-ref-placeholder { display: grid; place-items: center; width: 100%; height: 100%; padding: 8px; color: var(--ui-text-secondary, var(--muted-foreground)); font-size: 11px; text-align: center; }
.cast-ref-meta { margin-top: 5px; min-width: 0; }
.cast-ref-role { display: block; font-weight: 600; }
.cast-ref-path { overflow: hidden; color: var(--ui-text-secondary, var(--muted-foreground)); font-size: 10px; text-overflow: ellipsis; white-space: nowrap; }
.cast-asset-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 10px; margin: 10px 0; }
.cast-asset { min-width: 0; margin: 0; }
.cast-asset-img { display: block; width: 100%; height: 140px; object-fit: cover; }
.cast-asset-audio { display: block; width: 100%; margin: 8px 0; }
.cast-asset-meta { margin: 7px 0; overflow-wrap: anywhere; }
.cast-refview { display: flex; flex-direction: column; align-items: center; gap: 8px; max-width: 92vw; max-height: 82vh; }
.cast-refview-img { display: block; max-width: 88vw; max-height: 72vh; object-fit: contain; border-radius: 9px; }
.cast-notice { margin: 9px 0; padding: 7px 9px; border-radius: 6px; color: var(--ui-text-secondary, var(--muted-foreground)); border: 1px solid var(--ui-stroke-secondary, var(--border)); }
.cast-notice--error { color: var(--ui-red); border-color: var(--ui-red); }
.cast-check { display: flex; align-items: center; gap: 5px; color: var(--ui-text-secondary, var(--muted-foreground)); font-size: 11px; }
.cast-file { max-width: 100%; color: var(--ui-text-secondary, var(--muted-foreground)); font-size: 11px; }
.cast-jobs { display: flex; flex-direction: column; gap: 7px; }
.cast-job { display: grid; grid-template-columns: minmax(110px, 1fr) 90px minmax(100px, 2fr); gap: 8px; align-items: start; }
.cast-job p { margin: 0; overflow-wrap: anywhere; }
.cast-pane { padding: 10px; color: var(--ui-text-primary, var(--foreground)); font: 12px/1.4 var(--ui-font, sans-serif); }
.cast-pane * { box-sizing: border-box; }
.cast-pane-head { display: flex; align-items: center; justify-content: space-between; gap: 6px; margin-bottom: 8px; }
.cast-pane-title { font-weight: 650; font-size: 14px; }
.cast-pane-list { display: flex; flex-direction: column; gap: 5px; max-height: 420px; overflow: auto; }
.cast-pane-item { display: flex; align-items: center; justify-content: space-between; gap: 6px; padding: 6px; border: 1px solid var(--ui-stroke-secondary, var(--border)); border-radius: 6px; }
.cast-pane-name { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
`;

async function request(ctx, path, options = {}) {
  let result;
  try {
    result = await ctx.rest(path, options);
  } catch (err) {
    // The Desktop transport rejects non-2xx with "STATUS: {json}"; recover the
    // backend's clean message instead of surfacing the raw envelope.
    throw new Error(restErrorMessage(err));
  }
  if (!result || result.ok === false) {
    throw new Error((result && result.error) || "Cast request failed");
  }
  return result;
}

function restErrorMessage(err) {
  const message = err && err.message ? String(err.message) : String(err || "Cast request failed");
  const start = message.indexOf("{");
  if (start >= 0) {
    try {
      const parsed = JSON.parse(message.slice(start));
      if (parsed && typeof parsed === "object" && typeof parsed.error === "string" && parsed.error) {
        return parsed.error;
      }
    } catch {}
  }
  return message;
}

function fileKind(file) {
  const type = (file.type || "").toLowerCase();
  if (type.startsWith("video/")) return "video";
  if (type.startsWith("audio/")) return "audio";
  return "image";
}

async function upload(ctx, file, metadata = {}) {
  const query = new URLSearchParams({ kind: fileKind(file), ...metadata });
  const bytes = typeof file.arrayBuffer === "function" ? await file.arrayBuffer() : file;
  return request(ctx, "/upload?" + query.toString(), {
    method: "POST",
    upload: { filename: file.name, contentType: file.type || "application/octet-stream", bytes },
  });
}

function actorBrief(actor) {
  const refs = (actor.refs || []).filter(ref => ref.path).map(ref =>
    `- ${ref.role || "reference"}: ${ref.path}${ref.notes ? ` (${ref.notes})` : ""}`
  ).join("\n") || "- No reference files attached";
  return [
    `Use the Cast tools to make a ComfyUI shot of @${actor.name}.`,
    `Cast character ID: ${actor.id}`,
    `Description: ${actor.description || "none"}`,
    `Locked identity clause: ${actor.locked_clause || "none"}`,
    `Reference files (use the primary seed/front/face reference first):\n${refs}`,
    `Call cast_get_actor for actor "${actor.id}" to verify the references, then call cast_generate with actor "${actor.id}" and a prompt containing @${actor.name}. Tell me the returned job ID and check its status with cast_jobs.`,
  ].join("\n\n");
}

async function sendActorToChat(ctx, actor) {
  const text = actorBrief(actor);
  try {
    if (await host.composer?.insertText?.(null, text)) {
      host.composer.focus?.(null);
      host.notify({ kind: "info", message: `Cast context for ${actor.name} was added to the chat composer.` });
      return true;
    }
  } catch {}
  try {
    if (typeof host.newChat === "function") await host.newChat();
    else host.navigate("/");
  } catch {
    host.navigate("/");
  }
  for (let attempt = 0; attempt < 25; attempt += 1) {
    try {
      if (await host.composer?.insertText?.("new", text)) {
        host.composer.focus?.("new");
        host.notify({ kind: "info", message: `Opened a chat with Cast context for ${actor.name}.` });
        return true;
      }
    } catch {}
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  try {
    const copied = await ctx.os?.writeClipboard?.(text);
    if (copied) {
      host.notify({ kind: "info", message: `Cast context for ${actor.name} was copied to the clipboard.` });
      return true;
    }
  } catch {}
  host.notify({ kind: "warning", message: `Could not open a composer for ${actor.name}. Try again from the Cast page.` });
  return false;
}

function useCastScope() {
  const activeConnectionId = useValue(host.state.connectionId) || "local";
  const focusedProfile = useValue(host.state.focusedSessionProfile) || "default";
  const focusedOwner = useValue(host.state.focusedSessionOwner);
  return [focusedOwner?.connectionId || activeConnectionId, focusedOwner?.profile || focusedProfile];
}

function useCastData(ctx) {
  const [connectionId, profile] = useCastScope();
  const scope = [connectionId, profile];
  const queryClient = useQueryClient();
  const actorsQuery = useQuery({
    queryKey: ["cast", ...scope, "actors"],
    queryFn: () => request(ctx, "/actors"),
    refetchOnMount: "always",
  });
  const propsQuery = useQuery({
    queryKey: ["cast", ...scope, "props"],
    queryFn: () => request(ctx, "/props"),
    refetchOnMount: "always",
  });
  const settingsQuery = useQuery({
    queryKey: ["cast", ...scope, "settings"],
    queryFn: () => request(ctx, "/settings"),
    refetchOnMount: "always",
  });
  const jobsQuery = useQuery({
    queryKey: ["cast", ...scope, "jobs"],
    queryFn: () => request(ctx, "/jobs"),
    refetchInterval: 4000,
    refetchOnMount: "always",
  });
  const assetsQuery = useQuery({
    queryKey: ["cast", ...scope, "assets"],
    queryFn: () => request(ctx, "/assets"),
    refetchOnMount: "always",
  });
  const load = useCallback(() => {
    return queryClient.invalidateQueries({ queryKey: ["cast", connectionId, profile] });
  }, [queryClient, connectionId, profile]);
  const error = [actorsQuery, propsQuery, settingsQuery, jobsQuery, assetsQuery]
    .find(query => query.error)?.error;

  return {
    actors: actorsQuery.data?.actors || [],
    props: propsQuery.data?.props || [],
    settings: settingsQuery.data?.settings || {},
    jobs: jobsQuery.data?.jobs || [],
    assets: assetsQuery.data?.assets || [],
    error: error ? (error.message || String(error)) : "",
    load,
  };
}

function Notice({ text, error }) {
  if (!text) return null;
  return jsxN("div", { className: "cast-notice" + (error ? " cast-notice--error" : ""), role: "status", children: text });
}

function CastSelect({ value, onValueChange, options, placeholder = "Select..." }) {
  return jsxsN(Select, {
    value,
    onValueChange,
    children: [
      jsxN(SelectTrigger, { className: "cast-select", children: jsxN(SelectValue, { placeholder }) }),
      jsxsN(SelectContent, {
        children: options.map(option => jsxN(SelectItem, {
          value: option.value,
          children: option.label,
        }, option.value)),
      }),
    ],
  });
}

function useReferenceMedia(ctx, refId) {
  const scope = useCastScope();
  return useQuery({
    queryKey: ["cast", ...scope, "reference", refId || ""],
    queryFn: () => request(ctx, "/refs/" + encodeURIComponent(refId) + "/data"),
    enabled: Boolean(refId),
    staleTime: 60_000,
    retry: false,
  });
}

function useAssetMedia(ctx, assetId) {
  const scope = useCastScope();
  return useQuery({
    queryKey: ["cast", ...scope, "asset-media", assetId || ""],
    queryFn: () => request(ctx, "/media/" + encodeURIComponent(assetId) + "/data"),
    enabled: Boolean(assetId),
    staleTime: 60_000,
    retry: false,
  });
}

function ReferenceViewer({ url, contentType, label, onClose }) {
  const isVideo = (contentType || "").startsWith("video/");
  return jsxN(Dialog, {
    open: true,
    onOpenChange: open => { if (!open) onClose(); },
    children: jsxN(DialogContent, {
      fitContent: true,
      className: "cast-ref-dialog",
      bodyClassName: "cast-refview",
      children: jsxsN("div", { children: [
        jsxN(DialogHeader, { children: jsxN(DialogTitle, { children: label }) }),
        isVideo
          ? jsxN("video", { src: url, controls: true, autoPlay: true, className: "cast-refview-img", "aria-label": label })
          : jsxN("img", { src: url, alt: label, className: "cast-refview-img" }),
      ] }),
    }),
  });
}

function ReferenceTile({ ctx, ref, actorName }) {
  const usable = Boolean(ref.path) && ref.exists !== false;
  const mediaQuery = useReferenceMedia(ctx, usable ? ref.id : null);
  const [viewing, setViewing] = useState(false);
  const url = mediaQuery.data?.data_url || null;
  const contentType = mediaQuery.data?.contentType || "";
  const label = actorName + " · " + (ref.role || "reference");
  const isVideo = contentType.startsWith("video/");
  const isImage = contentType.startsWith("image/");
  const viewable = Boolean(url && (isImage || isVideo));

  return jsxsN("div", { className: "cast-ref", children: [
    jsxN(Button, {
      type: "button",
      variant: "outline",
      className: "cast-ref-thumb",
      disabled: !viewable,
      onClick: viewable ? () => setViewing(true) : undefined,
      "aria-label": "View " + label + " reference",
      title: viewable ? "Click to view full size" : undefined,
      children: viewable
        ? (isVideo
          ? jsxN("video", { src: url, className: "cast-ref-img", muted: true, playsInline: true })
          : jsxN("img", { src: url, alt: label, className: "cast-ref-img", loading: "lazy" }))
        : jsxN("span", { className: "cast-ref-placeholder", children: !usable ? "Missing file" : mediaQuery.isError ? "Reference unavailable" : mediaQuery.isLoading ? "Loading..." : "Unsupported reference" }),
    }),
    jsxsN("div", { className: "cast-ref-meta", children: [
      jsxN("span", { className: "cast-ref-role", children: ref.role || "reference" }),
      jsxN("div", { className: "cast-ref-path", title: ref.path || "", children: ref.path || "No file" }),
    ] }),
    viewing && viewable ? jsxN(ReferenceViewer, {
      url,
      contentType,
      label,
      onClose: () => setViewing(false),
    }) : null,
  ] });
}

function GeneratePanel({ ctx, actors, props, settings, onQueued }) {
  const [prompt, setPrompt] = useState("");
  const [actor, setActor] = useState("none");
  const [kind, setKind] = useState(settings.default_kind || "h3_image");
  const [width, setWidth] = useState(settings.width ?? WORKFLOW_DEFAULTS.h3_image.width);
  const [height, setHeight] = useState(settings.height ?? WORKFLOW_DEFAULTS.h3_image.height);
  const [frames, setFrames] = useState(settings.frames ?? WORKFLOW_DEFAULTS.h3_image.frames);
  const [selectedProps, setSelectedProps] = useState([]);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    if (!settings.default_kind) return;
    const defaults = WORKFLOW_DEFAULTS[settings.default_kind] || WORKFLOW_DEFAULTS.h3_image;
    setKind(settings.default_kind);
    setWidth(settings.width ?? defaults.width);
    setHeight(settings.height ?? defaults.height);
    setFrames(settings.frames ?? defaults.frames);
  }, [settings.default_kind, settings.width, settings.height, settings.frames]);

  const changeKind = next => {
    const defaults = WORKFLOW_DEFAULTS[next] || WORKFLOW_DEFAULTS.h3_image;
    setKind(next);
    setWidth(defaults.width);
    setHeight(defaults.height);
    setFrames(defaults.frames);
  };

  const generate = async () => {
    if (!prompt.trim()) { setError("Write a shot prompt first."); return; }
    setBusy(true); setError(""); setNotice("");
    const body = { prompt, kind, width: Number(width), height: Number(height), frames: Number(frames), prop_ids: selectedProps };
    if (actor && actor !== "none") body.actor = actor;
    try {
      const result = await request(ctx, "/generate", { method: "POST", body });
      setNotice(`Queued ${result.job.id}. Use Jobs to follow it.`);
      setPrompt("");
      onQueued?.();
    } catch (exc) { setError(exc.message || String(exc)); }
    finally { setBusy(false); }
  };

  const actorOptions = [
    { value: "none", label: "None / text only" },
    ...actors.map(item => ({ value: item.id, label: `@${item.name}` })),
  ];
  const workflowOptions = [
    { value: "h3_image", label: "H3 image" },
    { value: "h3_image_edit", label: "H3 edit (0x0 follows reference)" },
    { value: "h3_video", label: "H3 video" },
  ];

  return jsxsN("section", { className: "cast-card", children: [
    jsxN("h3", { children: "Generate a shot" }),
    jsxsN("label", { className: "cast-field", children: ["Prompt", jsxN(Textarea, {
      className: "cast-textarea", value: prompt, onChange: event => setPrompt(event.target.value),
      placeholder: "A cinematic portrait of @Hercules ...",
    })] }),
    jsxsN("div", { className: "cast-grid", children: [
      jsxsN("label", { className: "cast-field", children: ["Character (optional)", jsxN(CastSelect, {
        value: actor, onValueChange: setActor, options: actorOptions,
      })] }),
      jsxsN("label", { className: "cast-field", children: ["Workflow", jsxN(CastSelect, {
        value: kind, onValueChange: changeKind, options: workflowOptions,
      })] }),
      jsxsN("label", { className: "cast-field", children: ["Width", jsxN(Input, { className: "cast-input", type: "number", value: width, onChange: event => setWidth(event.target.value) })] }),
      jsxsN("label", { className: "cast-field", children: ["Height", jsxN(Input, { className: "cast-input", type: "number", value: height, onChange: event => setHeight(event.target.value) })] }),
      jsxsN("label", { className: "cast-field", children: ["Frames", jsxN(Input, { className: "cast-input", type: "number", value: frames, onChange: event => setFrames(event.target.value) })] }),
    ] }),
    props.length ? jsxsN("div", { className: "cast-card", children: [
      jsxN("div", { className: "cast-muted cast-tiny", children: "Props attached as ordered references" }),
      jsxsN("div", { className: "cast-row", children: props.map(prop => jsxsN("label", { className: "cast-check", children: [
        jsxN(Checkbox, {
          checked: selectedProps.includes(prop.id),
          onCheckedChange: checked => setSelectedProps(current => checked ? [...current, prop.id] : current.filter(id => id !== prop.id)),
          "aria-label": prop.name,
        }),
        prop.name,
      ] }, prop.id)) }),
    ] }) : null,
    jsxsN("div", { className: "cast-actions", children: [
      jsxN(Button, { variant: "default", disabled: busy, onClick: generate, children: busy ? "Queueing..." : "Queue generation" }),
      jsxN("span", { className: "cast-muted cast-tiny", children: "@name attaches that character's primary reference." }),
    ] }),
    jsxN(Notice, { text: notice, error: false }),
    jsxN(Notice, { text: error, error: true }),
  ] });
}

function ActorCard({ ctx, actor, onChanged }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const addReference = async event => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    setBusy(true); setError("");
    try {
      await upload(ctx, file, { actor_id: actor.id });
      onChanged?.();
    } catch (exc) { setError(exc.message || String(exc)); }
    finally { setBusy(false); }
  };
  return jsxsN("article", { className: "cast-card", children: [
    jsxsN("div", { className: "cast-head", children: [
      jsxsN("div", { children: [
        jsxN("h3", { children: `@${actor.name}` }),
        jsxN("div", { className: "cast-muted cast-tiny", children: `${actor.source === "studio-reel" ? "Studio Reel library" : "Cast library"} · ${actor.ref_count || (actor.refs || []).length} refs` }),
      ] }),
      jsxN(Button, { variant: "outline", onClick: () => sendActorToChat(ctx, actor), children: "Send to chat" }),
    ] }),
    actor.description ? jsxN("p", { children: actor.description }) : null,
    actor.locked_clause ? jsxN("p", { className: "cast-muted", children: `Identity: ${actor.locked_clause}` }) : null,
    (actor.refs || []).length ? jsxN("div", { className: "cast-ref-grid", "aria-label": `References for ${actor.name}`, children: actor.refs.map(ref => jsxN(ReferenceTile, { ctx, ref, actorName: actor.name }, ref.id)) }) : jsxN("p", { className: "cast-muted", children: "No reference files yet." }),
    jsxsN("div", { className: "cast-actions", children: [
      jsxN(Input, { className: "cast-file", type: "file", accept: "image/*,video/*", disabled: busy, onChange: addReference, "aria-label": `Add reference for ${actor.name}` }),
    ] }),
    jsxN(Notice, { text: error, error: true }),
  ] });
}

function CharactersPanel({ ctx, actors, onChanged }) {
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [locked, setLocked] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const create = async () => {
    if (!name.trim()) { setError("Character name is required."); return; }
    setBusy(true); setError("");
    try {
      await request(ctx, "/actors", { method: "POST", body: { name, description, locked_clause: locked } });
      setName(""); setDescription(""); setLocked(""); onChanged?.();
    } catch (exc) { setError(exc.message || String(exc)); }
    finally { setBusy(false); }
  };
  return jsxsN("section", { children: [
    jsxsN("div", { className: "cast-card", children: [
      jsxN("h3", { children: "New character" }),
      jsxsN("div", { className: "cast-grid", children: [
        jsxsN("label", { className: "cast-field", children: ["Name", jsxN(Input, { className: "cast-input", value: name, onChange: event => setName(event.target.value) })] }),
        jsxsN("label", { className: "cast-field", children: ["Description", jsxN(Input, { className: "cast-input", value: description, onChange: event => setDescription(event.target.value) })] }),
        jsxsN("label", { className: "cast-field", children: ["Locked identity clause", jsxN(Input, { className: "cast-input", value: locked, onChange: event => setLocked(event.target.value) })] }),
      ] }),
      jsxsN("div", { className: "cast-actions", children: [jsxN(Button, { variant: "default", disabled: busy, onClick: create, children: busy ? "Adding..." : "Add character" })] }),
      jsxN(Notice, { text: error, error: true }),
    ] }),
    ...actors.map(actor => jsxN(ActorCard, { ctx, actor, onChanged }, actor.id)),
  ] });
}

function PropsPanel({ ctx, props, onChanged }) {
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [file, setFile] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const add = async () => {
    if (!name.trim()) { setError("Prop name is required."); return; }
    setBusy(true); setError("");
    try {
      if (file) await upload(ctx, file, { prop_name: name, description });
      else await request(ctx, "/props", { method: "POST", body: { name, description } });
      setName(""); setDescription(""); setFile(null); onChanged?.();
    } catch (exc) { setError(exc.message || String(exc)); }
    finally { setBusy(false); }
  };
  return jsxsN("section", { children: [
    jsxsN("div", { className: "cast-card", children: [
      jsxN("h3", { children: "New prop" }),
      jsxsN("div", { className: "cast-grid", children: [
        jsxsN("label", { className: "cast-field", children: ["Name", jsxN(Input, { className: "cast-input", value: name, onChange: event => setName(event.target.value) })] }),
        jsxsN("label", { className: "cast-field", children: ["Description", jsxN(Input, { className: "cast-input", value: description, onChange: event => setDescription(event.target.value) })] }),
      ] }),
      jsxN(Input, { className: "cast-file", type: "file", accept: "image/*,video/*", onChange: event => setFile(event.target.files?.[0] || null), "aria-label": "Prop reference file" }),
      jsxsN("div", { className: "cast-actions", children: [jsxN(Button, { variant: "default", disabled: busy, onClick: add, children: busy ? "Adding..." : "Add prop" })] }),
      jsxN(Notice, { text: error, error: true }),
    ] }),
    ...props.map(prop => jsxN("article", { className: "cast-card", children: [
      jsxN("h3", { children: prop.name }),
      prop.description ? jsxN("p", { children: prop.description }) : null,
      jsxN("p", { className: "cast-muted cast-tiny", children: prop.path || "Text-only prop; attach it by description in the prompt." }),
    ] }, prop.id)),
  ] });
}

function SettingsPanel({ ctx, settings, onSaved }) {
  const [draft, setDraft] = useState(settings);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => setDraft(settings), [settings]);
  const set = (key, value) => setDraft(current => ({ ...current, [key]: value }));
  const changeDefaultKind = next => {
    const defaults = WORKFLOW_DEFAULTS[next] || WORKFLOW_DEFAULTS.h3_image;
    setDraft(current => ({ ...current, default_kind: next, ...defaults }));
  };
  const save = async () => {
    setBusy(true); setError("");
    try {
      await request(ctx, "/settings", { method: "PUT", body: {
        default_kind: draft.default_kind || "h3_image", width: Number(draft.width), height: Number(draft.height),
        frames: Number(draft.frames), steps: Number(draft.steps),
      } });
      onSaved?.();
    } catch (exc) { setError(exc.message || String(exc)); }
    finally { setBusy(false); }
  };
  const workflowOptions = [
    { value: "h3_image", label: "H3 image" },
    { value: "h3_image_edit", label: "H3 edit" },
    { value: "h3_video", label: "H3 video" },
  ];
  return jsxsN("section", { className: "cast-card", children: [
    jsxN("h3", { children: "Generation defaults" }),
    jsxsN("div", { className: "cast-grid", children: [
      jsxsN("label", { className: "cast-field", children: ["Workflow", jsxN(CastSelect, {
        value: draft.default_kind || "h3_image", onValueChange: changeDefaultKind, options: workflowOptions,
      })] }),
      jsxsN("label", { className: "cast-field", children: ["Width", jsxN(Input, { className: "cast-input", type: "number", value: draft.width ?? 0, onChange: event => set("width", event.target.value) })] }),
      jsxsN("label", { className: "cast-field", children: ["Height", jsxN(Input, { className: "cast-input", type: "number", value: draft.height ?? 0, onChange: event => set("height", event.target.value) })] }),
      jsxsN("label", { className: "cast-field", children: ["Frames", jsxN(Input, { className: "cast-input", type: "number", value: draft.frames ?? 0, onChange: event => set("frames", event.target.value) })] }),
      jsxsN("label", { className: "cast-field", children: ["Steps", jsxN(Input, { className: "cast-input", type: "number", value: draft.steps ?? 0, onChange: event => set("steps", event.target.value) })] }),
    ] }),
    jsxsN("div", { className: "cast-actions", children: [jsxN(Button, { variant: "default", disabled: busy, onClick: save, children: busy ? "Saving..." : "Save defaults" })] }),
    jsxN(Notice, { text: error, error: true }),
  ] });
}

function AssetCard({ ctx, asset, actorId, onChanged }) {
  const usable = Boolean(asset.path) && asset.exists !== false;
  const mediaQuery = useAssetMedia(ctx, usable ? asset.id : null);
  const [viewing, setViewing] = useState(false);
  const [propName, setPropName] = useState(asset.name || "Generated prop");
  const [busy, setBusy] = useState("");
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const url = mediaQuery.data?.data_url || null;
  const contentType = mediaQuery.data?.contentType || "";
  const mediaKind = contentType.split("/")[0] || asset.kind || "image";
  const viewable = Boolean(url && (mediaKind === "image" || mediaKind === "video"));
  const metadata = [
    asset.kind ? `Type: ${asset.kind}` : "",
    asset.width && asset.height ? `${asset.width} x ${asset.height}` : "",
    asset.duration_seconds ? `${Number(asset.duration_seconds).toFixed(2)} s` : "",
    asset.sha256 ? `SHA-256 ${asset.sha256.slice(0, 12)}` : "",
    asset.job_id ? `Job: ${asset.job_id}` : "",
  ].filter(Boolean).join(" · ");

  const attachReference = async () => {
    if (!actorId) { setError("Select a character first."); return; }
    setBusy("reference"); setError(""); setNotice("");
    try {
      await request(ctx, "/actors/" + encodeURIComponent(actorId) + "/refs", {
        method: "POST",
        body: { asset_id: asset.id, role: "reference", notes: `Reused from ${asset.id}` },
      });
      setNotice("Reference added to the selected character.");
      onChanged?.();
    } catch (exc) { setError(exc.message || String(exc)); }
    finally { setBusy(""); }
  };

  const attachProp = async () => {
    if (!propName.trim()) { setError("Prop name is required."); return; }
    setBusy("prop"); setError(""); setNotice("");
    try {
      await request(ctx, "/props", {
        method: "POST",
        body: {
          name: propName.trim(), description: `Reused from Cast asset ${asset.id}`,
          asset_id: asset.id, kind: asset.kind || "image",
        },
      });
      setNotice("Prop created from the same asset file.");
      onChanged?.();
    } catch (exc) { setError(exc.message || String(exc)); }
    finally { setBusy(""); }
  };

  let preview;
  if (!usable) preview = jsxN("span", { className: "cast-ref-placeholder", children: "Missing file" });
  else if (viewable) preview = jsxN(Button, {
    type: "button", variant: "outline", className: "cast-ref-thumb",
    onClick: () => setViewing(true), "aria-label": `View ${asset.name}`,
    children: mediaKind === "video"
      ? jsxN("video", { src: url, className: "cast-asset-img", muted: true, playsInline: true })
      : jsxN("img", { src: url, alt: asset.name, className: "cast-asset-img", loading: "lazy" }),
  });
  else if (mediaKind === "audio" && url) preview = jsxN("audio", { src: url, controls: true, className: "cast-asset-audio" });
  else preview = jsxN("span", { className: "cast-ref-placeholder", children: mediaQuery.isError ? "Preview unavailable; reuse is still available" : mediaQuery.isLoading ? "Loading preview..." : "Preview unavailable" });

  return jsxsN("article", { className: "cast-card cast-asset", children: [
    preview,
    jsxsN("div", { className: "cast-asset-meta", children: [
      jsxN("h3", { children: asset.name }),
      metadata ? jsxN("p", { className: "cast-muted cast-tiny", children: metadata }) : null,
      jsxN("div", { className: "cast-ref-path", title: asset.path || "", children: asset.path || "No file" }),
    ] }),
    jsxsN("label", { className: "cast-field", children: ["Prop name", jsxN(Input, {
      value: propName, onChange: event => setPropName(event.target.value),
      "aria-label": `Prop name for ${asset.name}`,
    })] }),
    jsxsN("div", { className: "cast-actions", children: [
      jsxN(Button, {
        type: "button", variant: "outline", disabled: !actorId || Boolean(busy), onClick: attachReference,
        children: busy === "reference" ? "Adding..." : "Use as character reference",
      }),
      jsxN(Button, {
        type: "button", variant: "default", disabled: Boolean(busy), onClick: attachProp,
        children: busy === "prop" ? "Adding..." : "Use as prop",
      }),
    ] }),
    jsxN(Notice, { text: notice, error: false }),
    jsxN(Notice, { text: error, error: true }),
    viewing && viewable ? jsxN(ReferenceViewer, {
      url, contentType, label: asset.name, onClose: () => setViewing(false),
    }) : null,
  ] });
}

function AssetsPanel({ ctx, actors, assets, onChanged }) {
  const [selectedActor, setSelectedActor] = useState("");
  const actorId = selectedActor || actors[0]?.id || "";
  const actorOptions = actors.map(actor => ({ value: actor.id, label: `@${actor.name}` }));
  return jsxsN("section", { children: [
    jsxsN("div", { className: "cast-card", children: [
      jsxN("h3", { children: "Generated assets" }),
      jsxN("p", { className: "cast-muted", children: "Preview masters and delivery files, then reuse the same asset without copying it." }),
      actors.length ? jsxsN("label", { className: "cast-field", children: ["Character for new references", jsxN(CastSelect, {
        value: actorId, onValueChange: setSelectedActor, options: actorOptions,
      })] }) : jsxN("p", { className: "cast-muted", children: "Create a character before adding asset references." }),
    ] }),
    assets.length ? jsxsN("div", { className: "cast-asset-grid", children: assets.map(asset => jsxN(AssetCard, {
      ctx, asset, actorId, onChanged,
    }, asset.id)) }) : jsxN("p", { className: "cast-muted", children: "No generated assets yet. Completed ComfyUI jobs will appear here." }),
  ] });
}

function JobsPanel({ jobs, assets }) {
  const assetMap = new Map(assets.map(asset => [asset.id, asset]));
  return jsxsN("section", { className: "cast-card", children: [
    jsxN("h3", { children: "Generation jobs" }),
    jobs.length ? jsxsN("div", { className: "cast-jobs", children: jobs.map(job => {
      let params = {}; try { params = JSON.parse(job.params_json || "{}"); } catch {}
      let result = {}; try { result = JSON.parse(job.result_json || "{}"); } catch {}
      const outputAssets = (result.assets || []).map(asset => assetMap.get(asset.id) || asset);
      return jsxsN("div", { className: "cast-job", children: [
        jsxsN("div", { children: [jsxN("strong", { children: job.kind }), jsxN("div", { className: "cast-muted cast-tiny", children: job.id })] }),
        jsxN("span", { className: "cast-muted", children: job.state }),
        jsxsN("div", { children: [
          jsxN("p", { children: params.prompt || "" }),
          job.error ? jsxN("p", { className: "cast-notice--error", children: job.error }) : null,
          outputAssets.length ? jsxN("p", { className: "cast-muted cast-tiny", children: `Outputs: ${outputAssets.map(asset => asset.name || asset.path).join(", ")}` }) : null,
        ] }),
      ] }, job.id);
    }) }) : jsxN("p", { className: "cast-muted", children: "No jobs yet. Queue a shot above or ask Hermes in chat." }),
  ] });
}

function CastPage({ ctx }) {
  const data = useCastData(ctx);
  const [tab, setTab] = useState("characters");
  const tabs = [["characters", "Characters"], ["props", "Props"], ["assets", "Assets"], ["settings", "Settings"], ["jobs", "Jobs"]];
  return jsxsN("div", { className: "cast-root", children: [
    jsxN("style", { children: CSS }),
    jsxsN("div", { className: "cast-head", children: [
      jsxsN("div", { children: [jsxN("h1", { className: "cast-title", children: "Cast" }), jsxN("p", { className: "cast-sub", children: "Characters, props, and ComfyUI shots, right here in Hermes." })] }),
      jsxN(Button, { variant: "outline", onClick: () => host.navigate("/"), children: "Open chat" }),
    ] }),
    jsxN(GeneratePanel, { ctx, actors: data.actors, props: data.props, settings: data.settings, onQueued: data.load }),
    jsxsN("div", { className: "cast-tabs", children: tabs.map(([id, label]) => jsxN(Button, {
      variant: tab === id ? "secondary" : "ghost",
      onClick: () => setTab(id),
      children: label,
    }, id)) }),
    jsxN(Notice, { text: data.error, error: true }),
    tab === "characters" ? jsxN(CharactersPanel, { ctx, actors: data.actors, onChanged: data.load }) : null,
    tab === "props" ? jsxN(PropsPanel, { ctx, props: data.props, onChanged: data.load }) : null,
    tab === "assets" ? jsxN(AssetsPanel, { ctx, actors: data.actors, assets: data.assets, onChanged: data.load }) : null,
    tab === "settings" ? jsxN(SettingsPanel, { ctx, settings: data.settings, onSaved: data.load }) : null,
    tab === "jobs" ? jsxN(JobsPanel, { jobs: data.jobs, assets: data.assets }) : null,
  ] });
}

function CastPane({ ctx }) {
  const { actors, load } = useCastData(ctx);
  return jsxsN("div", { className: "cast-pane", children: [
    jsxN("style", { children: CSS }),
    jsxsN("div", { className: "cast-pane-head", children: [
      jsxN("span", { className: "cast-pane-title", children: "Cast" }),
      jsxN(Button, { variant: "outline", onClick: () => host.navigate(ROUTE), children: "Open page" }),
    ] }),
    jsxN("div", { className: "cast-muted cast-tiny", children: "Send a character and its reference paths to chat." }),
    jsxsN("div", { className: "cast-pane-list", children: actors.length ? actors.map(actor => jsxsN("div", { className: "cast-pane-item", children: [
      jsxN("span", { className: "cast-pane-name", title: `@${actor.name}`, children: `@${actor.name}` }),
      jsxN(Button, { variant: "ghost", onClick: () => sendActorToChat(ctx, actor), children: "Send to chat" }),
    ] }, actor.id)) : jsxN("div", { className: "cast-muted", children: "No characters loaded." }) }),
    jsxN(Button, { variant: "outline", onClick: load, children: "Refresh" }),
  ] });
}

export default {
  id: "cast",
  name: "Cast",
  register(ctx) {
    const contributions = [
      { id: "page", area: ROUTES_AREA, title: "Cast", data: { path: ROUTE }, render: () => jsxN(CastPage, { ctx }) },
      { id: "nav", area: SIDEBAR_NAV_AREA, data: { path: ROUTE, label: "Cast", codicon: "person" } },
      { id: "palette", area: PALETTE_AREA, data: { id: "cast.open", label: "Open Cast", keywords: ["characters", "comfyui", "props"], run: () => host.navigate(ROUTE) } },
      { id: "chat-pane", area: "panes", title: "Cast", data: { placement: "right", width: "320px" }, render: () => jsxN(CastPane, { ctx }) },
    ];
    if (ctx.registerMany) ctx.registerMany(contributions);
    else for (const contribution of contributions) ctx.register(contribution);
  },
};
