/* Cutroom REST API client */

async function req(url, options = {}) {
  const res = await fetch(url, {
    headers: options.body instanceof FormData ? undefined : { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  if (res.status === 401 && window.location.pathname !== "/login") {
    window.location.href = "/login";
    throw new Error("Authentication required");
  }
  if (!res.ok) {
    let msg = `Request failed (${res.status})`;
    try {
      const err = await res.json();
      msg = err.detail || err.error || msg;
    } catch (_) {}
    throw new Error(msg);
  }
  return res.json();
}

export const api = {
  logout: () => req("/api/logout", { method: "POST" }),
  getSystem: () => req("/api/system"),
  getSettings: () => req("/api/settings"),
  patchSettings: (body) => req("/api/settings", { method: "PATCH", body: JSON.stringify(body) }),
  browseFs: (path = "") => req(`/api/fs/browse?path=${encodeURIComponent(path)}`),

  listProjects: () => req("/api/projects"),
  getProject: (id) => req(`/api/projects/${id}`),
  createProject: (body) => req("/api/projects", { method: "POST", body: JSON.stringify(body) }),
  deleteProject: (id) => req(`/api/projects/${id}`, { method: "DELETE" }),
  loadTradesDemo: () => req("/api/projects/demo/trades", { method: "POST" }),

  uploadMedia: (projectId, files, meta = {}) => {
    const fd = new FormData();
    for (const f of files) fd.append("files", f);
    if (meta.speaker) fd.append("speaker", meta.speaker);
    if (meta.location) fd.append("location", meta.location);
    if (meta.role) fd.append("role", meta.role);
    if (meta.kind) fd.append("kind", meta.kind);
    return req(`/api/projects/${projectId}/media/upload`, { method: "POST", body: fd });
  },
  importLocalMedia: (projectId, paths, meta = {}) =>
    req(`/api/projects/${projectId}/media/import-local`, {
      method: "POST",
      body: JSON.stringify({ paths, ...meta }),
    }),
  updateAsset: (projectId, assetId, body) =>
    req(`/api/projects/${projectId}/media/${assetId}`, { method: "PATCH", body: JSON.stringify(body) }),
  deleteAsset: (projectId, assetId) =>
    req(`/api/projects/${projectId}/media/${assetId}`, { method: "DELETE" }),

  updateScript: (projectId, raw_script, auto_match = true) =>
    req(`/api/projects/${projectId}/script`, {
      method: "PUT",
      body: JSON.stringify({ raw_script, auto_match }),
    }),
  assembleProject: (projectId) => req(`/api/projects/${projectId}/assemble`, { method: "POST" }),

  updateSyncGroup: (projectId, groupId, body) =>
    req(`/api/projects/${projectId}/sync-groups/${groupId}`, { method: "PATCH", body: JSON.stringify(body) }),

  updateBeat: (projectId, beatId, body) =>
    req(`/api/projects/${projectId}/beats/${beatId}`, { method: "PATCH", body: JSON.stringify(body) }),

  updateClip: (projectId, clipId, body) =>
    req(`/api/projects/${projectId}/clips/${clipId}`, { method: "PATCH", body: JSON.stringify(body) }),
  splitClip: (projectId, clipId, at_timeline_sec, second_camera_asset_id = null) =>
    req(`/api/projects/${projectId}/clips/${clipId}/split`, {
      method: "POST",
      body: JSON.stringify({ at_timeline_sec, second_camera_asset_id }),
    }),
  deleteClip: (projectId, clipId) =>
    req(`/api/projects/${projectId}/clips/${clipId}`, { method: "DELETE" }),

  updateProjectSettings: (projectId, body) =>
    req(`/api/projects/${projectId}/settings`, { method: "PATCH", body: JSON.stringify(body) }),

  restoreRevision: (projectId, index) =>
    req(`/api/projects/${projectId}/revisions/${index}/restore`, { method: "POST" }),

  sendDirectorPrompt: (projectId, prompt, provider, scope) =>
    req(`/api/projects/${projectId}/director`, {
      method: "POST",
      body: JSON.stringify({ prompt, provider, scope }),
    }),

  startExport: (projectId, body) =>
    req(`/api/projects/${projectId}/export`, { method: "POST", body: JSON.stringify(body) }),
  getExportStatus: (projectId, exportId) =>
    req(`/api/projects/${projectId}/exports/${exportId}`),

  mediaUrl: (projectId, assetId, useProxy = true) =>
    `/api/media/${projectId}/${assetId}${useProxy ? "?proxy=1" : "?proxy=0"}`,
};
