import {
  encodeId,
  escapeHTML,
  humanActor,
  itemDuration,
  itemSource,
  itemTime,
  list,
} from "/assets/ui/value_utils.mjs";
import {
  formatTime,
} from "/assets/ui/timeline_utils.mjs";
import {
  relationLabel,
  relationText,
  renderConfidence,
  renderPairs,
  renderSigil,
  statusLabel,
  statusTone,
} from "/assets/ui/render_utils.mjs";
import {
  reviewItems,
  selectedReviewItem,
  shownItems,
  transcriptItems,
} from "/assets/ui/filter_utils.mjs";

export function renderPanel(state) {
  if (state.activePanel === "transcript") return renderTranscriptPanel(state);
  if (state.activePanel === "lesson") return renderLessonPanel(state);
  return renderReviewPanel(state);
}

function renderHiddenHeading(title, count) {
  return `<div class="panel-header visually-hidden"><h2>${escapeHTML(title)}</h2><p class="kicker">${count} ${count === 1 ? "item" : "items"}</p></div>`;
}

function renderSearch(state) {
  return `<label class="search-field"><span class="visually-hidden">Search this view</span>
    <input type="search" data-query value="${escapeHTML(state.query, "")}" placeholder="Search words, people, kinds"></label>`;
}

function renderMore(shown, all) {
  if (shown >= all) return "";
  return `<p class="list-more"><button class="secondary-button" data-action="show-more">Show more</button> <span>${shown} of ${all}</span></p>`;
}

function renderReviewPanel(state) {
  const items = reviewItems(state);
  const selected = selectedReviewItem(state);
  const shown = shownItems(state, items, items.indexOf(selected));
  const all = list(state.data?.lesson?.transcript_suggestions).filter((item) => {
    return !state.activeSourceId || itemSource(item) === state.activeSourceId;
  });
  const kinds = [...new Set(all.map((item) => String(item.content_kind || "other")))].sort();
  return `<section class="content-panel review" id="panel-review" role="tabpanel" aria-labelledby="tab-review">
    ${renderHiddenHeading("Suggestions to review", items.length)}
    ${all.length ? `<div class="panel-tools">
      <label class="kind-filter"><span class="visually-hidden">Kind of evidence</span><select data-review-kind>
        <option value="all">All kinds</option>${kinds.map((kind) => `<option value="${escapeHTML(kind)}" ${state.reviewKind === kind ? "selected" : ""}>${escapeHTML(kind.replaceAll("_", " "))}</option>`).join("")}
      </select></label>
      ${renderSearch(state)}
    </div>` : ""}
    ${items.length ? `<ol class="evidence-list review-list" aria-label="Suggestions waiting for review">${shown.map((item) => renderReviewItem(item, selected)).join("")}</ol>${renderMore(shown.length, items.length)}`
      : renderEmptyQueue(state, all.length)}
  </section>`;
}

function renderEmptyQueue(state, hidden) {
  if (hidden) {
    return `<div class="empty-state queue-empty"><strong>Nothing matches</strong><p>Clear the search or choose all kinds to see the other ${hidden === 1 ? "suggestion" : `${hidden} suggestions`}.</p></div>`;
  }
  if (!list(state.data?.media).length) {
    return `<div class="empty-state queue-empty"><strong>Add a recording to start</strong><p>Import an audio or video file. It is copied into this project and stays on this device.</p>${renderImport(state)}</div>`;
  }
  const links = list(state.data?.lesson?.relation_suggestions).filter((item) => item.relation_type === "local:speaker_alignment").length;
  return `<div class="empty-state queue-empty"><strong>Nothing left to review</strong><p>Every suggestion for this recording has a decision. New results from local processing appear here.${links ? ` ${links} automatic speaker ${links === 1 ? "link names" : "links name"} speakers only as “anonymous speaker”; choosing a person in a decision replaces that.` : ""}</p></div>`;
}

export function renderImport(state) {
  return `<label class="file-button ${state.importing ? "is-busy" : ""}">
    <input type="file" accept="audio/*,video/*" data-import-file ${state.importing ? "disabled" : ""}>
    <span>${state.importing ? "Importing…" : "Import recording"}</span>
  </label>`;
}

function renderReviewItem(item, selected) {
  const eventId = encodeId(item.event_id);
  const start = itemTime(item);
  const end = start + itemDuration(item);
  const tone = statusTone(item.review_status);
  const active = selected?.event_id === item.event_id;
  return `<li class="evidence-card is-${tone} ${active ? "is-selected" : ""}" data-review-card="${eventId}" data-select-review="${eventId}">
    <button class="time-button" tabindex="${active ? "0" : "-1"}" data-play-span data-start="${start}" data-end="${end}" data-source="${escapeHTML(itemSource(item))}" aria-label="Play ${formatTime(start, false)} to ${formatTime(end, false)}">${formatTime(start, false)}</button>
    ${renderSigil(tone)}
    <div class="entry-body">
      <button class="claim" data-claim="${eventId}" aria-current="${active ? "true" : "false"}" tabindex="${active ? "0" : "-1"}"><span class="${active ? "marked" : ""}" data-claim-text>${escapeHTML(item.display_text)}</span></button>
      <p class="status-line">
        <span class="visually-hidden">${escapeHTML(statusLabel(item.review_status))}</span>
        <span class="kind-label">${escapeHTML(String(item.content_kind || "evidence").replaceAll("_", " "))}</span>
        <span>${escapeHTML(item.actor_role, "unattributed")}</span>
        <span>${renderConfidence(item.confidence)}</span>
      </p>
    </div>
  </li>`;
}

function renderTranscriptPanel(state) {
  const items = transcriptItems(state);
  const shown = shownItems(state, items);
  return `<section class="content-panel" id="panel-transcript" role="tabpanel" aria-labelledby="tab-transcript">
    ${renderHiddenHeading("Transcript", items.length)}
    <div class="panel-tools">${renderSearch(state)}</div>
    ${items.length ? `<ol class="transcript-list" aria-label="Accepted evidence in order of time">${shown.map((item) => renderTranscriptItem(state, item)).join("")}</ol>${renderMore(shown.length, items.length)}`
      : `<div class="empty-state"><strong>${state.query ? "Nothing matches" : "No accepted evidence yet"}</strong><p>${state.query ? "Clear the search to see the whole transcript." : "Accept suggestions in the review list. They appear here in order of time."}</p></div>`}
  </section>`;
}

function renderTranscriptItem(state, item) {
  const editable = humanActor(state);
  const eventId = encodeId(item.event_id);
  const tone = statusTone(item.review_status || "human_accepted");
  const start = itemTime(item);
  const end = start + itemDuration(item);
  return `<li class="transcript-entry is-${tone}">
    <button class="time-button" data-play-span data-start="${start}" data-end="${end}" data-source="${escapeHTML(itemSource(item))}" aria-label="Play ${formatTime(start, false)} to ${formatTime(end, false)}">${formatTime(start, false)}</button>
    ${renderSigil(tone)}
    <div class="entry-body">
      <p class="claim">${escapeHTML(item.display_text)}</p>
      <p class="status-line">
        <span>${escapeHTML(statusLabel(item.review_status || "human_accepted"))}</span>
        <span class="kind-label">${escapeHTML(String(item.content_kind || "evidence").replaceAll("_", " "))}</span>
        <span>${escapeHTML(item.actor_role, "unattributed")}</span>
      </p>
    </div>
    ${editable ? `<div class="entry-actions">
      <button class="text-button" data-edit="${eventId}">Edit</button>
      ${item.source_suggestion_id ? `<button class="text-button" data-withdraw="${eventId}" data-busy-key="withdraw-${eventId}">Back to review</button>` : ""}
    </div>` : ""}
  </li>`;
}

function renderLessonPanel(state) {
  const lesson = state.data?.lesson || {};
  const summary = lesson.summary || {};
  return `<section class="content-panel lesson-panel" id="panel-lesson" role="tabpanel" aria-labelledby="tab-lesson">
    <h2 class="visually-hidden">Lesson notes</h2>
    <p class="lesson-overview">${escapeHTML(summary.overview, "Notes appear here once evidence has been reviewed.")}</p>
    ${renderMoments(summary.key_moments)}
    ${renderRelationSuggestions(state, lesson.relation_suggestions)}
    ${renderFeedback(summary.feedback)}
    ${renderPractice(state, list(lesson.practice_plan?.tasks))}
    ${renderBookmarks(state, list(lesson.bookmarks))}
    <div class="lesson-pair">
      ${renderStatistics(lesson.statistics)}
      ${renderProvenance(lesson)}
    </div>
    <section class="lesson-section"><h3>Read this before you reuse the notes</h3>
      <ol class="limitations">${list(lesson.limitations).map((item) => `<li>${escapeHTML(item)}</li>`).join("") || "<li>No limitations recorded.</li>"}</ol></section>
  </section>`;
}

function renderTime(point, precise = false) {
  return `<button class="time-button" data-seek="${itemTime(point)}" data-source="${escapeHTML(itemSource(point))}" aria-label="Play from ${formatTime(itemTime(point), precise)}">${formatTime(itemTime(point), precise)}</button>`;
}

function renderEmpty(title, text) {
  return `<li class="empty-state"><strong>${title}</strong><p>${text}</p></li>`;
}

function renderRelationSuggestions(state, suggestions) {
  const actor = humanActor(state);
  const items = list(suggestions).filter((item) => {
    return item?.relation_type === "local:assigned_for_practice";
  });
  return `<section class="lesson-section"><h3>Suggested practice links</h3>
    <p class="supporting section-note">Found by simple rules in the transcript. They repeat what was said and do not judge it.</p>
    <ol class="moment-list">${items.map((item) => {
      const relationId = encodeId(item.relation_id);
      return `<li>${renderTime(item)}
        <div class="entry-body"><p class="moment-type">${renderSigil("suggested")} Suggested: ${escapeHTML(relationLabel(item.relation_type))}</p>
          <p class="moment-text">${escapeHTML(relationText(item.label, item.relation_type))}</p>
          <p class="supporting">Accept the transcript evidence it points to first. The text of a link cannot be edited.</p>
          <div class="row-actions"><button class="secondary-button" data-accept-relation="${relationId}" data-busy-key="relation-${relationId}" ${actor ? "" : "disabled"}>Accept link</button>
            <button class="text-button" data-reject-relation="${relationId}" data-busy-key="relation-${relationId}" ${actor ? "" : "disabled"}>Reject link</button></div></div></li>`;
    }).join("") || renderEmpty("No suggested links", "Practice instructions found in the transcript appear here for review.")}</ol></section>`;
}

function renderMoments(moments) {
  const items = list(moments);
  return `<section class="lesson-section"><h3>Key moments</h3>
    <ol class="moment-list">${items.map((item) => {
      return `<li>${renderTime(item)}
        <div class="entry-body"><p class="moment-text">${escapeHTML(relationText(item.label, item.relation_type))}</p><p class="moment-type">${escapeHTML(relationLabel(item.relation_type, "moment"))}</p></div></li>`;
    }).join("") || renderEmpty("No key moments yet", "Reviewed links between evidence appear here in order of time.")}</ol></section>`;
}

function renderFeedback(feedback) {
  const items = list(feedback);
  return `<section class="lesson-section"><h3>Feedback</h3>
    <ol class="feedback-list">${items.map((item) => `<li>${renderTime(item)}
      <div class="entry-body"><p class="moment-text">${escapeHTML(item.text)}</p><p class="status-line"><span>${escapeHTML(item.actor_role)}</span><span>${escapeHTML(statusLabel(item.review_status))}</span></p></div></li>`).join("")
      || renderEmpty("No feedback yet", "Reviewed feedback from the teacher appears here.")}</ol></section>`;
}

function renderPractice(state, tasks) {
  const actor = humanActor(state);
  return `<section class="lesson-section"><div class="section-heading"><h3>Practice plan</h3><span class="count-label">${tasks.filter((item) => item.completed).length} of ${tasks.length} done</span></div>
    <ul class="practice-list">${tasks.map((item) => `<li><label><input type="checkbox" data-practice="${encodeId(item.task_id)}"
      ${item.completed ? "checked" : ""} ${actor ? "" : "disabled"}><span>${escapeHTML(item.text)}</span></label></li>`).join("") || renderEmpty("No practice task yet", "Tasks appear here once the evidence behind them is accepted.")}</ul></section>`;
}

function renderBookmarks(state, bookmarks) {
  return `<section class="lesson-section"><div class="section-heading"><h3>Bookmarks</h3>
    <button class="secondary-button" data-action="open-bookmark" ${humanActor(state) && state.activeSourceId ? "" : "disabled"}>Bookmark this moment</button></div>
    <ul class="bookmark-list">${bookmarks.map((item) => `<li>${renderTime(item)}
      <div class="entry-body"><p class="moment-text">${escapeHTML(item.label)}</p></div></li>`).join("") || renderEmpty("No bookmarks yet", "Bookmark a moment while you listen to find it again.")}</ul></section>`;
}

function renderStatistics(statistics = {}) {
  const pairs = Object.entries(statistics).filter(([, value]) => typeof value !== "object");
  return `<section class="lesson-section"><h3>Lesson in numbers</h3>
    <dl class="definition-grid">${renderPairs(pairs) || "<dt>State</dt><dd>No evidence yet</dd>"}</dl></section>`;
}

function renderProvenance(lesson) {
  const graph = lesson.source_graph || {};
  const pairs = Object.entries(graph).filter(([, value]) => typeof value !== "object");
  return `<section class="lesson-section"><h3>Where the notes come from</h3>
    <dl class="definition-grid">${renderPairs(pairs) || "<dt>Mode</dt><dd>Local only</dd>"}</dl></section>`;
}
