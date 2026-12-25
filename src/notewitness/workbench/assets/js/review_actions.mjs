/** Decisions about evidence, and the dialogs that lead to them. */

import { reviewItems } from "/assets/ui/filter_utils.mjs";
import { chosenActorId, encodeId, humanActor, list, sourceName, speakerKey } from "/assets/ui/value_utils.mjs";

export function createReviewActions(c) {
  const { app, state } = c;

  const suggestion = (eventId) => list(state.data?.lesson?.transcript_suggestions)
    .find((item) => encodeId(item.event_id) === eventId);
  const accepted = (eventId) => list(state.data?.lesson?.full_transcript)
    .find((item) => encodeId(item.event_id) === eventId);

  function requireReviewer() {
    const actor = humanActor(state);
    if (actor) return actor;
    c.setNotice("Choose who is reviewing first, at the top of the page.", "error");
    app.querySelector("[data-author], [data-action='open-reviewer-setup']")?.focus();
    return null;
  }

  function setAttribution(eventId, actorId) {
    const item = suggestion(eventId);
    if (!item || !actorId) return;
    state.attribution.set(item.event_id, actorId);
    const key = speakerKey(item);
    if (key) state.speakerAttribution.set(key, actorId);
  }

  /** Send one decision, reload, and move on only if the person is still on this suggestion. */
  function decide(eventId, activity, send) {
    return c.runMutation(`review-${eventId}`, activity, async () => {
      await send();
      const stayed = state.activeReviewId === eventId;
      if (state.dialog?.eventId === eventId) c.closeDialog();
      await c.load({ quiet: true });
      if (stayed) c.focusSelection();
    });
  }

  function announce(what, undo) {
    const left = reviewItems(state).length;
    c.setNotice(`${what} ${left ? `${left} left to review.` : "Nothing left to review in this view."}`, "success", undo);
  }

  async function acceptSuggestion(eventId) {
    const author = requireReviewer();
    const item = suggestion(eventId);
    if (!author || !item) return;
    const actorId = chosenActorId(state, item);
    if (!actorId) {
      c.selectReview(eventId);
      c.setNotice("Choose who is speaking or playing first. Then press Enter and accept.", "warning");
      app.querySelector("[data-attribution]")?.focus();
      return;
    }
    const saved = await decide(eventId, "Accepting", () => c.change("/api/review/accept", {
      event_id: item.event_id,
      actor_id: actorId,
      author_id: author.id,
      reason: "Accepted after listening.",
    }));
    if (saved) announce("Accepted.", item.event_id);
  }

  async function rejectSuggestion(eventId) {
    const author = requireReviewer();
    const item = suggestion(eventId);
    if (!author || !item) return;
    const saved = await decide(eventId, "Rejecting", () => c.change("/api/review/reject", {
      event_id: item.event_id,
      author_id: author.id,
      reason: "Rejected after listening.",
    }));
    if (saved) announce("Rejected.", item.event_id);
  }

  /** Put a decided suggestion back into the queue. The decision stays in the revision record. */
  async function withdrawDecision(eventId) {
    const author = requireReviewer();
    if (!author) return;
    const saved = await c.runMutation(`withdraw-${encodeId(eventId)}`, "Undoing", async () => {
      const result = await c.change("/api/review/withdraw", {
        event_id: eventId,
        author_id: author.id,
        reason: "Decision withdrawn.",
      });
      state.activeReviewId = encodeId(result.record_ids[0]);
      state.activePanel = "review";
      state.query = "";
      state.reviewKind = "all";
      await c.load({ quiet: true });
      c.focusSelection();
    });
    if (saved) c.setNotice("The suggestion is back in the list.", "success");
  }

  async function reviewRelation(relationId, decision) {
    const author = requireReviewer();
    if (!author) return;
    const accepting = decision === "accept";
    const saved = await c.runMutation(`relation-${relationId}`, accepting ? "Accepting the link" : "Rejecting the link", async () => {
      await c.change(`/api/review/relations/${decision}`, {
        relation_id: decodeURIComponent(relationId),
        author_id: author.id,
        reason: accepting ? "Accepted after checking the linked evidence." : "Rejected after checking the linked evidence.",
      });
      await c.load({ quiet: true });
    });
    if (saved) c.setNotice(accepting ? "Link accepted. The practice plan is updated." : "Link rejected.", "success");
  }

  function openRevision(eventId, mode) {
    if (!requireReviewer()) return;
    const suggested = mode === "revise-suggestion";
    const item = suggested ? suggestion(eventId) : accepted(eventId);
    if (!item || (suggested && typeof item.body_value !== "string")) return;
    c.openDialog({
      mode,
      eventId,
      recordId: item.event_id,
      suggestedActorId: item.actor_id,
      hasText: typeof item.body_value === "string",
      originalText: item.display_text || "",
      values: {
        replacement_text: item.display_text || "",
        actor_id: suggested ? chosenActorId(state, item) : item.actor_id,
        reason: suggested ? "Corrected while listening." : "Corrected afterwards.",
      },
    });
  }

  function openBookmarkDialog() {
    if (!requireReviewer() || !state.activeSourceId) return;
    c.openDialog({
      mode: "bookmark",
      sourceId: state.activeSourceId,
      sourceName: sourceName(state, state.activeSourceId),
      timeSeconds: state.media.currentTime,
      values: { label: "" },
    });
  }

  const openReviewerSetup = () => c.openDialog({ mode: "reviewer-setup", values: { role: "" } });

  async function submitDialog() {
    const { dialog } = state;
    if (!dialog) return;
    if (dialog.mode === "reviewer-setup") await submitReviewer(dialog);
    else if (dialog.mode === "discard-take") c.discardTake();
    else {
      const author = requireReviewer();
      if (!author) return;
      if (dialog.mode === "bookmark") await submitBookmark(dialog, author);
      else await submitRevision(dialog, author);
    }
  }

  async function submitReviewer(dialog) {
    const role = dialog.values.role.trim();
    if (!role) return;
    const bytes = crypto.getRandomValues(new Uint8Array(12));
    const actorId = `actor:local-${Array.from(bytes, (item) => item.toString(16).padStart(2, "0")).join("")}`;
    const saved = await c.runMutation("reviewer-setup", "Setting up the reviewer", async () => {
      await c.change("/api/actors", { actor_id: actorId, role });
      state.authorId = actorId;
      if (state.dialog === dialog) c.closeDialog();
      await c.load({ quiet: true });
    });
    if (saved) c.setNotice(`You are reviewing as ${role}.`, "success");
  }

  async function submitBookmark(dialog, author) {
    const label = dialog.values.label.trim();
    if (!label) return;
    const saved = await c.runMutation("bookmark", "Saving the bookmark", async () => {
      await c.change("/api/bookmarks", {
        source_id: dialog.sourceId,
        start_us: Math.round(dialog.timeSeconds * 1e6),
        duration_us: 0,
        label,
        author_id: author.id,
      });
      if (state.dialog === dialog) c.closeDialog();
      await c.load({ quiet: true });
    });
    if (saved) c.setNotice("Bookmark saved. You find it under Lesson notes.", "success");
  }

  async function submitRevision(dialog, author) {
    const text = dialog.values.replacement_text.trim();
    const reason = dialog.values.reason.trim();
    const actorId = dialog.values.actor_id;
    if (!reason || !actorId || (dialog.hasText && !text)) return;
    const body = { event_id: dialog.recordId, actor_id: actorId, author_id: author.id, reason };
    if (dialog.hasText) body.replacement_text = text;
    if (dialog.mode === "revise-suggestion") {
      setAttribution(dialog.eventId, actorId);
      const saved = await decide(dialog.eventId, "Saving your version", () => c.change("/api/review/accept", body));
      if (saved) announce("Your version is accepted.", dialog.recordId);
      return;
    }
    const saved = await c.runMutation(`revision-${dialog.eventId}`, "Saving your version", async () => {
      await c.change("/api/review/revise", body);
      if (state.dialog === dialog) c.closeDialog();
      await c.load({ quiet: true });
    });
    if (saved) c.setNotice("Your version is saved. The earlier one stays in the revision record.", "success");
  }

  async function updatePractice(taskId, completed) {
    const author = requireReviewer();
    const saved = author && await c.runMutation(`practice-${taskId}`, "Saving", async () => {
      await c.change("/api/practice", { task_id: decodeURIComponent(taskId), completed, author_id: author.id });
      await c.load({ quiet: true });
    });
    if (saved) c.setNotice(completed ? "Marked as done." : "Marked as open again.", "success");
    else c.render(); // shows the state that is actually stored
  }

  return {
    acceptSuggestion,
    rejectSuggestion,
    withdrawDecision,
    reviewRelation,
    setAttribution,
    openRevision,
    openBookmarkDialog,
    openReviewerSetup,
    submitDialog,
    updatePractice,
  };
}
