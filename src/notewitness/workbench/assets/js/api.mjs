/** Same-origin requests to the local workbench server. */

const API_PATH_ERROR = "request path must be a same-origin relative /api/... path.";
const ENCODED_PATH_SEPARATOR = /%2f|%5c/i;

/** Server codes that would mean nothing to the person reading them. */
const PLAIN_ERRORS = new Map([
  ["job_attempt_limit_reached", "This run has been tried too often. Start a new one."],
  ["job_not_retryable", "This run cannot be repeated. Start a new one."],
  ["job_store_failed", "The list of processing runs in the project folder could not be read."],
  ["local_io_failed", "The project folder could not be read or written. Check free space and permissions."],
  ["local_runtime_not_configured", "No local tools are set up."],
  ["origin_or_csrf_rejected", "This tab belongs to an earlier start of the workbench. Open the current launch link."],
  ["processing_job_already_active", "Another run is still going. Wait for it or cancel it first."],
  ["project_changed", "The project was changed elsewhere in the meantime."],
  ["project_projection_failed", "The project file could not be read. Run “notewitness validate” on it for details."],
  ["selected_local_runtime_not_ready", "The tool for this run is not ready. Check the runtime configuration."],
  ["source_is_not_project_media", "This recording is not stored in the project."],
]);

export class RequestError extends Error {
  constructor(message, status, code = "") {
    super(message);
    this.name = "RequestError";
    this.status = status;
    this.code = code;
  }
}

function localApiPath(path) {
  if (
    typeof path !== "string"
    || !path.startsWith("/api/")
    || /[\\\s]/.test(path)
    || ENCODED_PATH_SEPARATOR.test(path)
  ) {
    throw new TypeError(API_PATH_ERROR);
  }
  const normalized = new URL(path, "https://notewitness.invalid");
  if (normalized.origin !== "https://notewitness.invalid" || !normalized.pathname.startsWith("/api/")) {
    throw new TypeError(API_PATH_ERROR);
  }
  return path;
}

export function createApi(c) {
  const projectSha = () => c.state.data?.project?.sha256 || "";

  function actionHeaders(contentType = "application/json") {
    return {
      "Content-Type": contentType,
      "X-NoteWitness-CSRF": c.state.data?.csrf_token || "",
    };
  }

  async function request(path, options = {}) {
    const headers = new Headers(options.headers || {});
    headers.set("X-NoteWitness-Session", c.sessionToken());
    const url = localApiPath(path);
    let response;
    try {
      response = await fetch(url, { ...options, credentials: "omit", headers });
    } catch {
      throw new RequestError("The workbench does not answer. Check that it is still running in the terminal.", 0);
    }
    if (response.ok) {
      return response.json().catch(() => {
        throw new RequestError("The answer of the workbench was incomplete. Try again.", 0);
      });
    }
    const payload = await response.json().catch(() => null);
    const code = String(payload?.error || "");
    throw new RequestError(
      PLAIN_ERRORS.get(code) || code || `${response.status} ${response.statusText}`,
      response.status,
      code,
    );
  }

  /** Send JSON. Changes to the project also name the version they were made against. */
  function post(path, body = {}) {
    return request(path, { method: "POST", headers: actionHeaders(), body: JSON.stringify(body) });
  }

  function change(path, body) {
    return post(path, { ...body, project_sha256: projectSha() });
  }

  return { actionHeaders, request, post, change };
}
