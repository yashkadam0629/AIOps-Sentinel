// Knowledge Base: upload documents, browse the index, semantic search, review runbook drafts.

import { api } from "../core/api.js";
import { hasRole } from "../core/auth.js";
import { $, h, mount } from "../core/dom.js";
import { dateTime, label, num } from "../core/format.js";
import { initPage } from "../core/layout.js";
import { dataTable } from "../components/table.js";
import { badge, card, empty, errorToast, loading, modal, toast } from "../components/ui.js";

if (initPage({ title: "Knowledge Base", crumb: "Intelligence / knowledge" })) {
  const docs = h("div", {}, loading(4));
  const results = h("div", { class: "stack-sm" });
  const runbooks = h("div", {}, loading(2));
  const fileInput = h("input", { type: "file", accept: ".pdf,.txt,.md,.markdown", class: "input", style: { paddingTop: "6px" } });
  const typeSelect = h("select", { class: "input" }, ["runbook", "troubleshooting", "infrastructure", "api", "database", "incident_report", "recovery", "other"]
    .map((t) => h("option", { value: t }, label(t))));
  const titleInput = h("input", { class: "input", placeholder: "Title (optional)" });
  const query = h("input", { class: "input", type: "search", placeholder: 'e.g. "Find previous incidents involving database connection exhaustion"', style: { flex: 1 } });
  const scope = h("select", { class: "input" }, [["all", "Documents and incidents"], ["documents", "Documents only"], ["incidents", "Past incidents only"]]
    .map(([v, t]) => h("option", { value: v }, t)));
  const canUpload = hasRole("operator");

  mount($("#content"),
    h("div", { class: "page-head" }, h("div", {}, h("h1", {}, "Knowledge Base"),
      h("div", { class: "lead" }, "Runbooks, documentation and resolved incidents used by the RAG Knowledge agent."))),
    h("div", { class: "grid main-side" },
      card("Search technical knowledge and incident history",
        h("div", { class: "stack" }, h("form", { class: "row wrap", onsubmit: (e) => { e.preventDefault(); search(); } },
          query, scope, h("button", { class: "btn primary", type: "submit" }, "Search")), results)),
      card("Upload a document", canUpload ? h("form", { class: "stack-sm", onsubmit: (e) => { e.preventDefault(); upload(); } },
        h("div", { class: "field" }, h("label", {}, "PDF, TXT or Markdown (max 10 MB)"), fileInput),
        h("div", { class: "field" }, h("label", {}, "Type"), typeSelect),
        h("div", { class: "field" }, h("label", {}, "Title"), titleInput),
        h("button", { class: "btn primary", type: "submit" }, "Upload and index"),
        h("p", { class: "subtle" }, "Uploaded text is treated as untrusted data: it informs investigations but can never trigger actions."))
        : h("p", { class: "muted" }, "Uploading needs the operator role."))),
    card("Indexed documents", docs),
    card("Generated runbooks awaiting review", runbooks));

  async function search() {
    if (query.value.trim().length < 2) return;
    mount(results, loading(3));
    try {
      const r = await api.get("/api/knowledge/search", { q: query.value.trim(), scope: scope.value, k: 6 });
      const hits = [...r.incidents, ...r.documents];
      mount(results, hits.length ? hits.map((k) => h("div", { class: "evidence historical" },
        h("div", { class: "ev-head" }, badge(k.source_type === "incident" ? "warn" : "info", label(k.source_type)), h("b", {}, k.title),
          h("span", { class: "spacer" }), h("span", { class: "subtle" }, `similarity ${num(k.similarity, 2)}`)),
        k.root_cause ? h("div", { class: "ev-body" }, `Root cause: ${label(k.root_cause)}`) : null,
        k.resolution_steps?.length ? h("div", { class: "subtle" }, `Resolution: ${k.resolution_steps.join("; ")}`) : null,
        h("div", { class: "ev-body muted" }, k.snippet.slice(0, 400)),
        h("div", { class: "ev-ref" }, `${k.source}${k.page ? ` p.${k.page}` : ""}`)))
        : empty("No sufficiently similar documents or incidents."));
    } catch (err) { errorToast(err); }
  }

  async function upload() {
    const file = fileInput.files[0];
    if (!file) return toast("Choose a file first", "error");
    const form = new FormData();
    form.append("file", file);
    form.append("doc_type", typeSelect.value);
    if (titleInput.value.trim()) form.append("title", titleInput.value.trim());
    try {
      const d = await api.upload("/api/knowledge/upload", form);
      toast(`Indexed "${d.title}" (${d.chunk_count} chunks)`, "success");
      fileInput.value = ""; titleInput.value = "";
      loadDocs();
    } catch (err) { errorToast(err); }
  }

  async function loadDocs() {
    const list = await api.get("/api/knowledge/documents");
    mount(docs, dataTable([
      { key: "title", label: "Title", sortable: true },
      { key: "filename", label: "File", render: (r) => h("span", { class: "mono" }, r.filename) },
      { key: "doc_type", label: "Type", sortable: true, render: (r) => label(r.doc_type) },
      { key: "chunk_count", label: "Chunks", sortable: true },
      { key: "size_bytes", label: "Size", render: (r) => `${num(r.size_bytes / 1024, 1)} KB` },
      { key: "status", label: "Status", render: (r) => badge(r.status) },
      { key: "trusted", label: "Trusted", render: (r) => (r.trusted ? "yes" : "no") },
      { key: "created_at", label: "Added", sortable: true, render: (r) => dateTime(r.created_at) },
      ...(hasRole("admin") ? [{ key: "actions", label: "", render: (r) => h("button", { class: "btn ghost sm", onclick: (e) => { e.stopPropagation(); remove(r); } }, "Delete") }] : []),
    ], list, { emptyText: "No documents yet. Run scripts/seed_knowledge.py or upload one." }));
  }

  async function remove(doc) {
    const ok = await modal({ title: "Delete document?", body: h("p", {}, `"${doc.title}" and its ${doc.chunk_count} indexed chunks will be removed.`),
      actions: [{ label: "Cancel", value: false }, { label: "Delete", kind: "danger", value: true }] });
    if (!ok) return;
    try { await api.del(`/api/knowledge/documents/${doc.id}`); toast("Document deleted", "success"); loadDocs(); } catch (err) { errorToast(err); }
  }

  async function loadRunbooks() {
    const list = await api.get("/api/knowledge/runbooks");
    mount(runbooks, dataTable([
      { key: "title", label: "Runbook" },
      { key: "status", label: "Status", render: (r) => badge(r.status) },
      { key: "created_at", label: "Created", render: (r) => dateTime(r.created_at) },
      { key: "review", label: "", render: (r) => h("button", { class: "btn sm", onclick: (e) => { e.stopPropagation(); review(r); } }, r.status === "pending_review" ? "Review" : "View") },
    ], list, { emptyText: "Use \"Draft runbook\" on a resolved incident to generate one." }));
  }

  async function review(rb) {
    const canReview = hasRole("approver") && rb.status === "pending_review";
    const decision = await modal({ title: rb.title, body: h("pre", { class: "code" }, rb.content),
      actions: canReview ? [{ label: "Close", value: null }, { label: "Reject", kind: "danger", value: "reject" }, { label: "Approve into knowledge base", kind: "success", value: "approve" }]
        : [{ label: "Close", value: null }] });
    if (!decision) return;
    try { await api.post(`/api/knowledge/runbooks/${rb.id}/${decision}`); toast(`Runbook ${decision}d`, "success"); loadRunbooks(); loadDocs(); }
    catch (err) { errorToast(err); }
  }

  loadDocs().catch(errorToast);
  loadRunbooks().catch(errorToast);
}
