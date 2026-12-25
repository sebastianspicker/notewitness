/** Clicks, input and keys, translated into actions. */

import { reviewItems } from "/assets/ui/filter_utils.mjs";
import { encodeId } from "/assets/ui/value_utils.mjs";

const TEXT_CONTROLS = "input, textarea, select, [contenteditable=true]";

export function createEventHandlers(c) {
  const { app, state } = c;

  function spanOf(button) {
    return [Number(button.dataset.start), Number(button.dataset.end), button.dataset.source];
  }

  /** First match wins, so the inner controls of a row come before the row itself. */
  const clicks = [
    ["[data-tab]", (tab) => c.selectPanel(tab.dataset.tab, true)],
    ["[data-play-span]", (button) => {
      const row = button.closest("[data-select-review]");
      if (row) c.selectReview(row.dataset.selectReview);
      c.playSpan(...spanOf(button));
    }],
    ["[data-review]", (item) => {
      openSuggestion(item.dataset.review);
      c.playSpan(...spanOf(item));
    }],
    ["[data-seek]", (button) => c.seek(Number(button.dataset.seek), button.dataset.source, true)],
    ["[data-accept]", (button) => c.acceptSuggestion(button.dataset.accept)],
    ["[data-reject]", (button) => c.rejectSuggestion(button.dataset.reject)],
    ["[data-revise]", (button) => c.openRevision(button.dataset.revise, "revise-suggestion")],
    ["[data-edit]", (button) => c.openRevision(button.dataset.edit, "revise-accepted")],
    ["[data-withdraw]", (button) => c.withdrawDecision(decodeURIComponent(button.dataset.withdraw))],
    ["[data-accept-relation]", (button) => c.reviewRelation(button.dataset.acceptRelation, "accept")],
    ["[data-reject-relation]", (button) => c.reviewRelation(button.dataset.rejectRelation, "reject")],
    ["[data-select-review]", (row) => c.selectReview(row.dataset.selectReview, true)],
    ["[data-cancel-job]", (button) => c.jobAction(button.dataset.cancelJob, "cancel")],
    ["[data-retry-job]", (button) => c.jobAction(button.dataset.retryJob, "retry")],
    ["[data-action]", (button) => c.action(button.dataset.action)],
  ];

  function handleClick(event) {
    for (const [selector, handle] of clicks) {
      const target = event.target.closest(selector);
      if (target) return handle(target);
    }
    return undefined;
  }

  /** From the timeline a suggestion may be hidden by another tab or a filter. */
  function openSuggestion(id) {
    if (state.activePanel !== "review") c.selectPanel("review");
    if (!reviewItems(state).some((item) => encodeId(item.event_id) === id)) {
      state.query = "";
      state.reviewKind = "all";
      c.refreshPanel();
    }
    c.selectReview(id);
  }

  const changes = [
    ["[data-author]", (field) => { state.authorId = field.value; c.render(); }],
    ["[data-source-select]", (field) => c.switchSource(field.value)],
    ["[data-review-kind]", (field) => { state.reviewKind = field.value; c.refreshReviewSurface(); }],
    ["[data-attribution]", (field) => c.setAttribution(field.dataset.attribution, field.value)],
    ["[data-lane-kind]", (field) => {
      if (field.checked) state.visibleLaneKinds.add(field.dataset.laneKind);
      else state.visibleLaneKinds.delete(field.dataset.laneKind);
      c.refreshTimeline();
    }],
    ["[data-practice]", (field) => c.updatePractice(field.dataset.practice, field.checked)],
    ["[data-import-file]", (field) => c.importMedia(field.files?.[0])],
    ["[data-run-kind]", (field) => { state.runKind = field.value; }],
    ["[data-tempo]", (field) => c.setTempo(field.value)],
    ["[data-consent]", (field) => { state.exportOptions.consent[field.dataset.consent] = field.checked; }],
    ["[data-export]", (field) => {
      const { type, checked, value } = field;
      state.exportOptions[field.dataset.export] = type === "checkbox" ? checked : type === "number" ? Number(value) : value;
      if (["format", "layer", "musicLayer"].includes(field.dataset.export)) c.refreshContextInspector();
    }],
  ];

  function handleChange(event) {
    const entry = changes.find(([selector]) => event.target.matches(selector));
    entry?.[1](event.target);
  }

  function handleInput(event) {
    const { target } = event;
    if (target.matches("[data-dialog-field]") && state.dialog) {
      state.dialog.values[target.dataset.dialogField] = target.value;
    } else if (target.matches("[data-query]")) {
      state.query = target.value;
      c.refreshReviewSurface();
    }
  }

  function handleSubmit(event) {
    if (!event.target.matches("[data-dialog-form]")) return;
    event.preventDefault();
    if (event.target.reportValidity()) c.submitDialog();
  }

  function neighbour(items, current, key) {
    if (key === "Home") return items[0];
    if (key === "End") return items.at(-1);
    return items[items.indexOf(current) + (key === "ArrowRight" ? 1 : -1)];
  }

  /** Arrow keys inside the tabs and inside one track of the timeline. */
  function moveSideways(event) {
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return false;
    const tab = event.target.closest('[role="tab"]');
    const item = event.target.closest(".lane-item");
    if (!tab && !item) return false;
    event.preventDefault();
    const items = [...(tab ? tab.parentElement : item.parentElement).children];
    const next = neighbour(items, tab || item, event.key);
    if (!next) return true;
    if (tab) c.selectPanel(next.dataset.tab, true);
    else {
      item.tabIndex = -1;
      next.tabIndex = 0;
      next.focus();
    }
    return true;
  }

  function moveInList(offset) {
    const items = reviewItems(state);
    const current = items.findIndex((item) => encodeId(item.event_id) === state.activeReviewId);
    const next = items[Math.max(0, Math.min(items.length - 1, current + offset))];
    if (next) c.selectReview(encodeId(next.event_id), true);
  }

  const steps = { j: 1, arrowdown: 1, k: -1, arrowup: -1 };
  const decisions = {
    a: (id) => c.acceptSuggestion(id),
    x: (id) => c.rejectSuggestion(id),
    r: (id) => c.openRevision(id, "revise-suggestion"),
  };

  function playSelection() {
    const button = app.querySelector("[data-context-inspector] [data-play-span]");
    if (button) c.playSpan(...spanOf(button));
  }

  function focusTrack(number) {
    const track = [...app.querySelectorAll("[data-lane]")]
      .find((lane) => lane.querySelector("kbd")?.textContent.trim() === number);
    track?.scrollIntoView({ block: "nearest" });
    track?.querySelector('.lane-item[tabindex="0"]')?.focus();
  }

  function handleKeydown(event) {
    if (event.defaultPrevented || event.metaKey || event.ctrlKey || event.altKey || state.dialog) return;
    const target = event.target instanceof Element ? event.target : document.body;
    if (moveSideways(event)) return;
    if (target.matches(TEXT_CONTROLS)) {
      if (event.key === "Enter" && target.matches("[data-attribution]")) {
        event.preventDefault();
        c.focusSelection();
      }
      return;
    }
    const key = event.key.toLowerCase();
    const onCard = target.matches("[data-claim]");
    // Buttons keep Space and Enter, except the selected card, where Space plays.
    if (target.matches("button, summary, a") && !onCard && (key === " " || key === "enter")) return;
    if (target.matches("[data-timeline-scroll]") && key.startsWith("arrow")) return;
    const reviewing = state.activePanel === "review" && state.activeReviewId;
    if (reviewing && key in steps) moveInList(steps[key]);
    else if (reviewing && key in decisions) {
      if (!event.repeat) decisions[key](state.activeReviewId);
    } else if (reviewing && key === "s") playSelection();
    else if (reviewing && key === "l") c.toggleLoop();
    else if (key === " ") c.togglePlayback();
    else if (/^[1-7]$/.test(key)) focusTrack(key);
    else return;
    event.preventDefault();
  }

  return { handleClick, handleChange, handleInput, handleSubmit, handleKeydown };
}
