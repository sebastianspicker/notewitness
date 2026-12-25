/** Local processing runs: start, cancel, retry, and follow their progress. */

import { ACTIVE_JOB_STATES, list } from "/assets/ui/value_utils.mjs";
import { processingTerminalTransition } from "/assets/ui/processing.mjs";

const POLL_MILLISECONDS = 2000;
const SLOWEST_POLL_MILLISECONDS = 30_000;

const TRANSITIONS = new Map([
  ["completed", ["Processing finished. New suggestions are ready to review.", "success"]],
  ["partial", ["Processing stopped, but part of the results is saved. You can review it, or resume the run under Tools.", "warning"]],
  ["failed", ["Processing did not work. The reason is listed under Tools.", "error"]],
]);

export function createProcessing(c) {
  const { app, state } = c;
  let timer = 0;
  let failures = 0;

  const running = () => list(state.processing?.jobs).some((job) => ACTIVE_JOB_STATES.includes(job.state));

  async function enqueueJob() {
    const kind = app.querySelector("[data-run-kind]")?.value;
    const sourceId = state.activeSourceId;
    if (!kind || !sourceId) return;
    const saved = await c.runMutation("enqueue-job", "Starting", async () => {
      await c.post("/api/jobs", { kind, source_id: sourceId });
      await refreshJobs();
    });
    if (saved) c.setNotice("Processing started. You can go on working.", "success");
  }

  async function jobAction(jobId, name) {
    const cancelling = name === "cancel";
    const saved = await c.runMutation(`${name}-${jobId}`, cancelling ? "Cancelling" : "Starting again", async () => {
      await c.post(`/api/jobs/${encodeURIComponent(jobId)}/${name}`);
      await refreshJobs();
    });
    if (saved) c.setNotice(cancelling ? "The run is being cancelled." : "Processing continues.", "success");
  }

  async function refreshJobs() {
    const previous = state.processing;
    state.processing = { runtime: {}, jobs: [], error: "", ...await c.request("/api/jobs") };
    failures = 0;
    const transition = processingTerminalTransition(previous?.jobs, state.processing.jobs);
    if (transition === "completed" || transition === "partial" || hasNewResults(previous?.jobs, state.processing.jobs)) {
      try {
        await c.load({ quiet: true, skipProcessing: true });
      } catch (error) {
        // Forget what was seen, so that the next poll notices the change again.
        state.processing = { ...state.processing, jobs: list(previous?.jobs) };
        throw error;
      }
    }
    else if (JSON.stringify(previous) !== JSON.stringify(state.processing)) c.refreshProcessing();
    if (transition) c.setNotice(...TRANSITIONS.get(transition));
    startJobPolling();
  }

  /** A run saves each finished step, and the project has changed with it. */
  function hasNewResults(before, after) {
    const known = new Map(list(before).map((job) => [job.job_id, list(job.completed_steps).length]));
    return list(after).some((job) => known.has(job.job_id) && list(job.completed_steps).length > known.get(job.job_id));
  }

  /** Keeps asking after an error, less often each time, so that a finished run is never missed. */
  async function poll() {
    timer = 0;
    try {
      await refreshJobs();
    } catch (error) {
      if (error.status === 401) {
        c.sessionLost(error);
        return;
      }
      failures += 1;
      state.processing = { ...state.processing, error: `The status is not up to date: ${error.message}` };
      c.refreshProcessing();
      startJobPolling();
    }
  }

  function startJobPolling() {
    if (timer || (!running() && !failures)) return;
    timer = window.setTimeout(poll, Math.min(SLOWEST_POLL_MILLISECONDS, POLL_MILLISECONDS * 2 ** failures));
  }

  function stopJobPolling() {
    window.clearTimeout(timer);
    timer = 0;
  }

  return { enqueueJob, jobAction, startJobPolling, stopJobPolling };
}
