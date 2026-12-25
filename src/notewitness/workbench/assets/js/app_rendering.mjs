/** Turns state into markup and keeps focus, scroll and open menus in place while doing so. */

import { encodeId } from "/assets/ui/value_utils.mjs";
import { renderContextInspector } from "/assets/ui/context.mjs";
import { renderDialog, renderNotice, renderUtilities, renderWorkbench } from "/assets/ui/shell.mjs";
import { renderPanel } from "/assets/ui/panels.mjs";
import { jobIndicator, renderProcessing } from "/assets/ui/processing.mjs";
import { renderTimeline } from "/assets/ui/timeline.mjs";
import { renderRecorder } from "/assets/ui/transport.mjs";
import { reviewItems } from "/assets/ui/filter_utils.mjs";

const SCROLLERS = [".content-panel", ".context-rail", ".tool-rail", "[data-timeline-scroll]"];

export function createRendering(c) {
  const { app, state } = c;
  let mutations = Promise.resolve();

  function parse(markup) {
    return new DOMParser().parseFromString(markup, "text/html").body;
  }

  function replaceMarkup(target, markup) {
    target.replaceChildren(...parse(markup).childNodes);
  }

  function paragraph(text) {
    const element = document.createElement("p");
    element.textContent = text;
    return element;
  }

  /** After this page nothing is left to stop a sound with. */
  function silence() {
    state.media?.pause();
    state.tuner?.stop();
    state.tuner = null;
    c.stopMetronome();
  }

  function renderFatalState(error) {
    silence();
    const main = document.createElement("main");
    main.className = "fatal-state";
    main.setAttribute("role", "alert");
    const kicker = paragraph("");
    kicker.className = "kicker";
    const title = document.createElement("h1");
    if (error?.status === 401) {
      kicker.textContent = "No workbench session in this tab";
      title.textContent = "Open the workbench from its launch link";
      main.append(
        kicker,
        title,
        paragraph("Each launch link opens the workbench once, in one browser tab. This tab was opened without it, the link was already used, or the workbench was restarted. Reloading here cannot help."),
        paragraph("Switch back to the tab the launch link opened. If that tab is closed, press Enter in the terminal running the workbench to print a new launch link, or stop the workbench there with Ctrl+C and start it again. Your saved project is not affected."),
      );
      app.replaceChildren(main);
      return;
    }
    kicker.textContent = "Local project unavailable";
    title.textContent = "The workbench could not open";
    const retry = document.createElement("button");
    retry.className = "primary-button";
    retry.dataset.action = "reload";
    retry.textContent = "Try again";
    main.append(kicker, title, paragraph(error?.message || "An unknown local error occurred."), retry);
    app.replaceChildren(main);
  }

  /** ``undo`` names a decided suggestion that the message offers to put back. */
  function setNotice(message, kind = "info", undo = "") {
    state.notice = message ? { message, kind, undo } : null;
    const region = app.querySelector("[data-notice-region]");
    if (region) replaceMarkup(region, renderNotice(state.notice));
  }

  function setBusy(key, busy) {
    if (busy) state.busy.add(key);
    else state.busy.delete(key);
    app.querySelectorAll(`[data-busy-key="${CSS.escape(key)}"]`).forEach((button) => {
      button.disabled = busy;
      button.setAttribute("aria-busy", String(busy));
    });
  }

  /** Decisions are saved one after the other, each against the project state it leaves behind. */
  function runMutation(key, activity, operation) {
    if (state.busy.has(key)) return Promise.resolve(false);
    setBusy(key, true);
    const run = mutations.then(() => performMutation(key, activity, operation));
    mutations = run;
    return run;
  }

  async function performMutation(key, activity, operation) {
    setNotice(`${activity}…`);
    try {
      await operation();
      return true;
    } catch (error) {
      await reportFailure(activity, error);
      return false;
    } finally {
      setBusy(key, false);
    }
  }

  async function reportFailure(activity, error) {
    if (error.status === 401) {
      sessionLost(error);
      return;
    }
    let message = `${activity} did not work: ${error.message}`;
    if (error.code === "project_changed") {
      await c.load({ quiet: true }).catch(() => undefined);
      message = "The project was changed elsewhere in the meantime. You now see the current version. Please check and try again.";
    }
    if (state.dialog) showDialogError(message);
    else setNotice(message, "error");
  }

  function sessionLost(error) {
    if (state.dialog) showDialogError("The workbench was restarted, so this tab can no longer save. Copy your text before you close it.");
    else if (state.captureState === "idle") renderFatalState(error);
    else setNotice("The workbench was restarted, so this tab can no longer save. Download your recording before you close it.", "error");
  }

  function openDialog(dialog) {
    state.dialog = { error: "", opener: selectorFor(document.activeElement), ...dialog };
    replaceSection("[data-editor-dialog]", renderDialog(state));
    openRenderedDialog();
  }

  function openRenderedDialog() {
    const dialog = app.querySelector("[data-editor-dialog]");
    if (state.dialog && dialog && !dialog.open) dialog.showModal();
  }

  function closeDialog() {
    const opener = state.dialog?.opener;
    state.dialog = null;
    app.querySelector("[data-editor-dialog]")?.close();
    if (opener) app.querySelector(opener)?.focus({ preventScroll: true });
  }

  function showDialogError(message) {
    state.dialog.error = message;
    setNotice("");
    const line = app.querySelector("[data-dialog-error]");
    if (line) {
      line.textContent = message;
      line.hidden = false;
    }
  }

  function selectorFor(element) {
    if (!element || !app.contains(element)) return "";
    const parts = [...element.attributes]
      .filter(({ name }) => name === "id" || name.startsWith("data-"))
      .map(({ name, value }) => `[${name}="${CSS.escape(value)}"]`);
    return parts.length ? element.tagName.toLowerCase() + parts.join("") : "";
  }

  function captureView() {
    const active = document.activeElement;
    return {
      focus: selectorFor(active),
      caret: active?.matches?.("textarea, input:not([type]), input[type='search']") ? active.selectionStart : null,
      panel: app.querySelector(".content-panel")?.id,
      scroll: SCROLLERS.map((selector) => {
        const element = app.querySelector(selector);
        return element ? [element.scrollLeft, element.scrollTop] : null;
      }),
      tracksOpen: Boolean(app.querySelector(".lane-picker")?.open),
    };
  }

  function restoreView(view) {
    const samePanel = app.querySelector(".content-panel")?.id === view.panel;
    SCROLLERS.forEach((selector, index) => {
      const element = app.querySelector(selector);
      if (!element || !view.scroll[index] || (selector === ".content-panel" && !samePanel)) return;
      [element.scrollLeft, element.scrollTop] = view.scroll[index];
    });
    const picker = app.querySelector(".lane-picker");
    if (picker) picker.open = view.tracksOpen;
    if (!view.focus) return;
    const target = app.querySelector(view.focus);
    target?.focus({ preventScroll: true });
    if (target && view.caret !== null) target.setSelectionRange?.(view.caret, view.caret);
  }

  function render() {
    const view = captureView();
    replaceMarkup(app, renderWorkbench(state));
    c.syncSource();
    openRenderedDialog();
    restoreView(view);
    c.syncTimelineView();
    c.markSelection();
    c.syncPlayback();
    c.syncPlaybackState();
  }

  /** Replace part of the page and put the focus back on the same control. */
  function keepingFocus(section, replace) {
    const focus = section.contains(document.activeElement) ? selectorFor(document.activeElement) : "";
    replace();
    if (focus) app.querySelector(focus)?.focus({ preventScroll: true });
  }

  function replaceSection(selector, markup) {
    const section = app.querySelector(selector);
    if (section) keepingFocus(section, () => section.replaceWith(...parse(markup).children));
  }

  function refreshPanel() {
    const panel = app.querySelector("[data-workspace-panel]");
    if (panel) keepingFocus(panel, () => replaceMarkup(panel, renderPanel(state)));
    app.querySelectorAll('[role="tab"]').forEach((tab) => {
      const selected = tab.dataset.tab === state.activePanel;
      tab.setAttribute("aria-selected", String(selected));
      tab.tabIndex = selected ? 0 : -1;
    });
  }

  /** Replace the rows but not the search field, so typing is never interrupted. */
  function refreshList() {
    const panel = app.querySelector(".content-panel");
    const tools = panel?.querySelector(".panel-tools");
    if (!tools) return refreshPanel();
    const next = parse(renderPanel(state)).firstElementChild;
    [...panel.children].forEach((child) => { if (child !== tools) child.remove(); });
    [...next.children].forEach((child) => { if (!child.matches(".panel-tools")) panel.append(child); });
  }

  function refreshContextInspector() {
    const inspector = app.querySelector("[data-context-inspector]");
    if (inspector) keepingFocus(inspector, () => replaceMarkup(inspector, renderContextInspector(state)));
    c.drawWaveform();
  }

  function syncReviewSelection() {
    const items = reviewItems(state);
    if (!items.some((item) => encodeId(item.event_id) === state.activeReviewId)) {
      state.activeReviewId = encodeId(items[0]?.event_id || "");
    }
  }

  function refreshReviewSurface() {
    // The other lists share the search field but not the selection.
    if (state.activePanel === "review") syncReviewSelection();
    refreshList();
    refreshContextInspector();
    c.markSelection();
  }

  /** Continue at the selected suggestion, unless the person is typing somewhere. */
  function focusSelection() {
    if (state.dialog || document.activeElement?.matches("input, textarea")) return;
    if (state.activeReviewId) focusReview(state.activeReviewId);
  }

  function focusReview(eventId) {
    const claim = app.querySelector(`[data-claim="${CSS.escape(eventId)}"]`);
    claim?.focus({ preventScroll: true });
    claim?.scrollIntoView({ block: "nearest" });
  }

  function selectReview(eventId, focus = false) {
    if (!reviewItems(state).some((item) => encodeId(item.event_id) === eventId)) return;
    if (eventId !== state.activeReviewId) {
      state.activeReviewId = eventId;
      c.leaveSpan();
    }
    if (!app.querySelector(`[data-review-card="${CSS.escape(eventId)}"]`)) refreshList();
    app.querySelectorAll("[data-review-card]").forEach((card) => {
      const selected = card.dataset.reviewCard === eventId;
      card.classList.toggle("is-selected", selected);
      card.querySelector("[data-claim-text]").classList.toggle("marked", selected);
      card.querySelector("[data-claim]").setAttribute("aria-current", String(selected));
      card.querySelectorAll("button").forEach((button) => { button.tabIndex = selected ? 0 : -1; });
    });
    refreshContextInspector();
    c.markSelection();
    if (focus) focusReview(eventId);
  }

  function refreshTimeline() {
    const before = app.querySelector("[data-timeline-scroll]");
    const scroll = before && [before.scrollLeft, before.scrollTop];
    replaceSection(".timeline-section", renderTimeline(state));
    const after = app.querySelector("[data-timeline-scroll]");
    if (scroll && after) [after.scrollLeft, after.scrollTop] = scroll;
    c.syncTimelineView();
    c.markSelection();
    c.syncPlayback();
  }

  function refreshProcessing() {
    replaceSection(".processing-section", renderProcessing(state));
    const indicator = app.querySelector("[data-job-indicator]");
    if (indicator) indicator.textContent = jobIndicator(state);
  }

  function refreshUtilities() {
    replaceSection(".utilities-section", renderUtilities(state));
  }

  function refreshRecorder() {
    replaceSection(".record-group", renderRecorder(state));
  }

  function selectPanel(name, focus = false) {
    if (!["review", "transcript", "lesson"].includes(name)) return;
    state.activePanel = name;
    if (name === "review") syncReviewSelection();
    refreshPanel();
    refreshContextInspector();
    c.markSelection();
    if (focus) app.querySelector(`#tab-${name}`)?.focus();
  }

  return {
    renderFatalState,
    setNotice,
    runMutation,
    sessionLost,
    openDialog,
    closeDialog,
    render,
    refreshPanel,
    refreshList,
    refreshContextInspector,
    refreshTimeline,
    refreshProcessing,
    refreshUtilities,
    refreshRecorder,
    refreshReviewSurface,
    selectReview,
    focusSelection,
    selectPanel,
  };
}
