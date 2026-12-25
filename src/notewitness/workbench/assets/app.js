import { createActions } from "/assets/js/actions.mjs";
import { createApi } from "/assets/js/api.mjs";
import { createEventHandlers } from "/assets/js/app_events.mjs";
import { createLoading } from "/assets/js/app_loading.mjs";
import { createRendering } from "/assets/js/app_rendering.mjs";
import { createWorkbenchState } from "/assets/js/app_state.mjs";
import { createPlayback } from "/assets/js/playback.mjs";
import { createProcessing } from "/assets/js/processing.mjs";
import { createTimelineView } from "/assets/js/timeline_view.mjs";

const SESSION_STORAGE_KEY = "notewitness.session";

/** The launch link carries the session in its fragment; a reload finds it in this tab's storage. */
function readSession() {
  const launched = new URLSearchParams(window.location.hash.slice(1)).getAll("session");
  let token = launched.length === 1 ? launched[0] : "";
  try {
    if (token) sessionStorage.setItem(SESSION_STORAGE_KEY, token);
    else token = sessionStorage.getItem(SESSION_STORAGE_KEY) || "";
  } catch {
    // Without storage the launch still works; a reload then needs a new link.
  }
  if (window.location.hash) {
    history.replaceState(null, "", `${window.location.pathname}${window.location.search}`);
  }
  return token;
}

const session = readSession();
const state = createWorkbenchState();
document.documentElement.dataset.theme = state.theme;

const c = { state, app: document.querySelector("#app"), sessionToken: () => session };
Object.assign(c, createApi(c));
Object.assign(c, createRendering(c));
Object.assign(c, createPlayback(c));
Object.assign(c, createTimelineView(c));
Object.assign(c, createLoading(c));
Object.assign(c, createProcessing(c));
Object.assign(c, createActions(c));
const events = createEventHandlers(c);

c.app.addEventListener("click", events.handleClick);
c.app.addEventListener("change", events.handleChange);
c.app.addEventListener("input", events.handleInput);
c.app.addEventListener("submit", events.handleSubmit);
c.app.addEventListener("pointerdown", c.handlePointer);
c.app.addEventListener("wheel", c.handleWheel, { passive: false });
c.app.addEventListener("scroll", (event) => {
  if (event.target.matches?.("[data-timeline-scroll]")) c.scheduleSync();
}, true);
c.app.addEventListener("cancel", (event) => {
  if (!event.target.matches("[data-editor-dialog]")) return;
  event.preventDefault();
  c.closeDialog();
}, true);
document.addEventListener("keydown", events.handleKeydown);
window.addEventListener("pointermove", c.handlePointer);
window.addEventListener("pointerup", c.handlePointer);
window.addEventListener("pointercancel", c.handlePointer);
window.addEventListener("resize", c.scheduleSync);
window.addEventListener("beforeunload", (event) => {
  if (state.captureState === "idle") return;
  // A recording that is not on disk yet would be lost.
  event.preventDefault();
  event.returnValue = "";
});
window.addEventListener("pagehide", () => {
  c.stopJobPolling();
  c.stopMetronome();
  state.tuner?.stop();
  state.take?.stream.getTracks().forEach((track) => track.stop());
});

c.load();
