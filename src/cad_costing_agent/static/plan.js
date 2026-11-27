"use strict";

// The manufacturing plan: the one table that decides what gets costed.
//
// A classic script loaded after app.js, features.js and suggestions.js, sharing
// `$`, `api`, `number`, `escapeHtml`, `state` and `selectFeature` with them.
//
// Every row holds two parallel sets of values that never mix:
//
//   system_suggested_*   what the system proposed, and what it estimated the
//                        time to be. Written once, when the plan is built.
//   user_*               what the engineer chose instead.
//
// **The system's proposal is never overwritten.** Editing a process or a time
// writes to the user side and leaves the prediction intact, so the estimate is
// persisted carrying both — which is the only reason a later learning step will
// have anything to learn from.
//
// The other rule this file exists to hold: an estimated time is a *proposal*.
// Generating one does not commit it. A row is costed only when the engineer
// accepts the estimate (`system_time_accepted`) or types a value, and a row with
// neither is left out of the request entirely rather than defaulted to zero.
//
// Nothing here computes a time or a cost. Times come from
// `/operations/estimate-time`, money comes from the backend's costing.

// Mirrors TimeSource in manufacturing_plan.py.
const TIME_SOURCE = { SYSTEM: "system", USER: "user", NEEDS_INPUT: "needs_input" };
const ACT = {
  PENDING: "pending",
  ACCEPTED: "accepted",
  EDITED: "edited",
  REJECTED: "rejected",
  ADDED: "added",
};

let manualCounter = 0;

// ------------------------------------------------------------------ building

function resetPlan() {
  state.plan = null;
  // Whatever this table was editing, it is not editing it any more. Leaving a
  // component id behind would let a later edit be attributed to a component
  // from a previous file.
  state.planComponentId = null;
  manualCounter = 0;
  // A proposal was for the plan that is gone.
  state.approachProposal = null;
  state.approachApplied = null;
  renderPlan();
}

/**
 * Build the plan from Step 19 suggestions, then ask the backend to estimate a
 * time for each. Estimating is not accepting: every row starts needing input.
 */
async function buildPlanFromSuggestions(result) {
  const operations = result.suggestions.map((suggestion, index) => ({
    operation_id: `OP-${String(index + 1).padStart(3, "0")}`,
    sequence_position: index + 1,
    feature_ids: suggestion.feature_id ? [suggestion.feature_id] : [],
    feature_label: suggestion.feature_label,
    // Needed to re-estimate: the subtype decides whether a drill breaks
    // through, and the type tells a blend from a face.
    feature_type: suggestion.feature_type,
    feature_subtype: suggestion.feature_subtype,
    operation_name: suggestion.operation_name,
    origin: "system",
    user_action: ACT.PENDING,
    system_suggested_operation: suggestion.operation_type,
    system_suggestion_confidence: suggestion.confidence,
    system_suggestion_rule: suggestion.rule_id,
    // The evidence behind the suggestion, carried into the persisted plan.
    //
    // This table builds the plan payload in the browser rather than calling
    // `build_plan`, so any field it does not copy never reaches the server and
    // is gone for good. Step 29 added both of these to the plan model and the
    // feedback record, and measuring the real database in Step 30 found all 713
    // stored records missing `feature_confidence` — the backend populated it,
    // and this builder dropped it on the way past.
    //
    // `source_type` the analytics layer can recover afterwards from the viewer
    // linkage; `feature_confidence` it cannot recover from anything, because the
    // CAD file is not stored. So losing it here loses it permanently.
    system_source_type: suggestion.source_type,
    system_feature_confidence: suggestion.feature_confidence,
    system_time_status: "needs_user_input",
    system_time_reason: "",
    system_time_evidence: [],
    system_time_assumptions: [],
    system_time_missing: [],
    system_setup_id: "SETUP-001",
    user_setup_id: null,
    system_time_profile_id: null,
    system_time_profile_version: null,
    system_time_profile_name: null,
    system_time_parameters: {},
    user_operation_type: null,
    user_setup_time: null,
    user_cycle_time: null,
    system_time_accepted: false,
    source_faces: suggestion.source_faces || [],
    source_facets: suggestion.source_facets || [],
    dimensions: suggestion.dimensions || {},
    system_drilling_steps: [],
    system_drilling_options: [],
    user_drilling_steps: null,
    user_machined: null,
    // Kept for the expandable "why" row; not part of the persisted plan model.
    // `_source_type` used to hold this too and has been removed: with the real
    // field carried above, a display-only duplicate is a second source of truth
    // for the same fact.
    _reason: suggestion.reason,
  }));

  // One setup holding everything: the same conservative default the backend
  // applies, and the opposite of the per-operation setup that made costs wrong.
  state.approachProposal = null;
  state.approachApplied = null;
  state.plan = {
    setups: [{
      setup_id: "SETUP-001",
      sequence_position: 1,
      name: "Setup 1",
      description: "",
      process_context: null,
      origin: "system",
      system_operation_ids: operations.map((o) => o.operation_id),
      system_grouping: "system_assumed",
      system_grouping_reason:
        "Every operation was placed in one setup, because nothing in the CAD proves a second " +
        "fixturing is needed.",
      system_grouping_confidence: "low",
      system_grouping_assumptions: [],
      system_setup_time_minutes: null,
      system_setup_time_source: null,
      user_action: "pending",
      user_setup_time_minutes: null,
      system_setup_time_accepted: false,
    }],
    operations,
    units: result.units,
    source_filename: result.filename,
    route_processes: decidedRouteProcesses(), as_formed_feature_types: decidedAsFormedTypes(),
  };
  renderPlan();

  if (!operations.length) return;

  $("ops-note").textContent = "Estimating times…";
  // Times are estimated under the selected published profile, so every
  // prediction can name the assumptions that produced it.
  const query = timeProfileQuery();

  let times;
  try {
    times = await api(`/operations/estimate-time${query}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        units: result.units,
        // A turned part's passes are worked out from the bar it is proposed to be
        // cut from (the system's proposal, so the estimate stays the system's).
        stock_diameter_mm: state.rawStock ? state.rawStock.system_diameter_mm : null,
        operations: operations.map((operation) => ({
          operation_id: operation.operation_id,
          operation_type: operation.system_suggested_operation,
          feature_id: operation.feature_ids[0] || null,
          feature_type: operation.feature_type,
          feature_subtype: operation.feature_subtype,
          dimensions: operation.dimensions,
          confidence: operation.system_suggestion_confidence,
        })),
      }),
    });
  } catch (error) {
    // A failed estimate leaves every row needing input, which is the safe
    // state — it must not leave rows looking costable.
    $("ops-note").textContent = "";
    showError(error.message);
    return;
  }

  const byId = new Map(times.estimates.map((entry) => [entry.operation_id, entry.estimate]));
  operations.forEach((operation) => {
    const estimate = byId.get(operation.operation_id);
    if (estimate) applyEstimate(operation, estimate);
  });

  const baselines = operations
    .map((o) => o.system_suggested_setup_time)
    .filter((v) => v !== null && v !== undefined);
  state.plan.setups[0].system_setup_time_minutes = baselines.length ? Math.max(...baselines) : null;
  state.plan.setups[0].system_setup_time_source = "largest_process_baseline";

  state.plan.time_profile_id = times.time_profile_id;
  state.plan.time_profile_version = times.time_profile_version;
  state.plan.time_profile_name = times.time_profile_name;

  state.planWarnings = times.warnings || [];
  renderPlan();
}

// The system's time estimate written onto a row, the way PlannedOperation's
// `with_estimate` does. Copied field by field: a field this builder drops never
// reaches the server.
function applyEstimate(operation, estimate) {
  operation.system_suggested_setup_time = estimate.setup_time_minutes;
  operation.system_suggested_cycle_time = estimate.cycle_time_minutes;
  operation.system_time_method = estimate.method;
  operation.system_time_confidence = estimate.confidence;
  operation.system_time_status = estimate.time_status;
  operation.system_time_reason = estimate.reason;
  operation.system_time_evidence = estimate.evidence || [];
  operation.system_time_assumptions = estimate.assumptions || [];
  operation.system_time_missing = estimate.missing || [];
  operation.system_time_profile_id = estimate.time_profile_id;
  operation.system_time_profile_version = estimate.time_profile_version;
  operation.system_time_profile_name = estimate.time_profile_name;
  operation.system_time_parameters = estimate.parameters || {};
  // How the hole is drilled, and the alternatives with their own times.
  operation.system_drilling_steps = estimate.drilling_steps || [];
  operation.system_drilling_options = estimate.drilling_options || [];
}

function timeProfileQuery() {
  const params = new URLSearchParams();
  if ($("time_profile_id").value) params.set("time_profile_id", $("time_profile_id").value);
  if ($("time_profile_version").value) params.set("time_profile_version", $("time_profile_version").value);
  return params.toString() ? `?${params}` : "";
}

// ------------------------------------------------------------------ welding
// A weld is not a recognized feature: the engineer adds it and types its
// length and size. Its time is the server's (`/operations/estimate-time`, under
// the selected time profile), and describing the weld again re-estimates it and
// clears any acceptance — what PlannedOperation.with_weld does.

async function estimateWeld(operation) {
  let times;
  try {
    times = await api(`/operations/estimate-time${timeProfileQuery()}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        units: "mm",
        operations: [{ operation_id: operation.operation_id, operation_type: "welding", weld: operation.weld }],
      }),
    });
  } catch (error) {
    showError(error.message);
    return;
  }
  applyEstimate(operation, times.estimates[0].estimate);
  operation.system_time_operation_type = "welding";
  operation.system_time_accepted = false;
  if (!state.plan.time_profile_id) {
    state.plan.time_profile_id = times.time_profile_id;
    state.plan.time_profile_version = times.time_profile_version;
    state.plan.time_profile_name = times.time_profile_name;
  }
  renderPlan();
}

function addWeld() {
  if (!state.plan) {
    state.plan = {
      setups: [], operations: [], units: "mm", source_filename: "",
      route_processes: decidedRouteProcesses(), as_formed_feature_types: decidedAsFormedTypes(),
    };
  }
  if (!state.plan.setups || !state.plan.setups.length) $("add-setup").click();
  manualCounter += 1;
  const target = setupsOf()[setupsOf().length - 1];
  const weld = {
    operation_id: `OP-WELD-${manualCounter}`,
    sequence_position: operationsInSetup(target.setup_id).length + 1,
    system_setup_id: target.setup_id,
    user_setup_id: null,
    feature_ids: [],
    feature_label: "",
    operation_name: `Weld ${manualCounter}`,
    origin: "user",
    user_action: ACT.ADDED,
    system_suggested_operation: null,
    system_suggestion_confidence: null,
    system_suggestion_rule: null,
    system_time_status: "needs_user_input",
    system_time_reason: "Enter the weld's length and size to estimate its time.",
    system_time_evidence: [],
    system_time_assumptions: [],
    system_time_missing: [],
    system_time_operation_type: null,
    user_operation_type: "welding",
    user_setup_time: null,
    user_cycle_time: null,
    system_time_accepted: false,
    source_faces: [],
    source_facets: [],
    dimensions: {},
    weld: { weld_type: "fillet", process: "mig", length_mm: null, size_mm: null },
  };
  state.plan.operations.push(weld);
  renumber();
  renderPlan();
}

// The weld's own description in place of a feature link: no weld is read from
// the CAD, so every figure here is typed.
function weldCell(operation) {
  const id = escapeHtml(operation.operation_id);
  const w = operation.weld || {};
  const choice = (field, options) =>
    `<select class="weld-field" data-id="${id}" data-field="${field}">` +
    options
      .map(([value, label]) => `<option value="${value}"${w[field] === value ? " selected" : ""}>${label}</option>`)
      .join("") +
    `</select>`;
  const number = (field, placeholder, title) =>
    `<input class="weld-field weld-num" type="number" min="0" step="any" data-id="${id}" data-field="${field}" ` +
    `value="${w[field] ?? ""}" placeholder="${placeholder}" title="${title}">`;
  return (
    `<div class="op-cell weld-cell">` +
    choice("weld_type", [["fillet", "Fillet"], ["butt", "Butt"]]) +
    choice("process", [["mig", "MIG"], ["tig", "TIG"]]) +
    number("length_mm", "length mm", "Weld length, mm — typed, not read from the CAD") +
    number("size_mm", w.weld_type === "butt" ? "plate mm" : "leg mm",
      w.weld_type === "butt" ? "Plate thickness, mm" : "Fillet leg length, mm") +
    `</div>`
  );
}

// ------------------------------------------------------------------ resolving
// The same three-branch resolution the backend applies, so what the table shows
// and what gets costed cannot disagree.

// The process the system's time is for: the suggested one, or — on a line no
// rule proposed, such as a weld the engineer added — the one recorded when its
// time was estimated. Mirrors PlannedOperation.estimated_for.
function estimatedFor(operation) {
  return operation.system_suggested_operation || operation.system_time_operation_type || null;
}

function systemTimeApplies(operation) {
  return (
    operation.system_time_status === "estimated" &&
    estimatedFor(operation) != null &&
    effectiveType(operation) === estimatedFor(operation) &&
    systemCycleForChoice(operation) > 0
  );
}

// Mirrors PlannedOperation.system_time_is_zero: an "estimated" time for the
// process now selected that is not above zero. It never applies, so it can be
// neither accepted nor costed, and the row reads as needing a time.
const ZERO_SYSTEM_TIME_NOTE =
  "The system's estimated cycle time for this operation is 0 min — the formula's result was " +
  "below what an estimate is reported to — so it is not a usable time and the operation is not " +
  "costed. Enter a cycle time. No minimum is assumed.";

// A typed cycle time of zero is a different statement from an estimate that
// rounds to zero: it says the work takes no time. The backend refuses it (a
// cycle time must be above zero), so it is never stored as the engineer's time;
// the row stays as needing a time and says why.
const ZERO_CYCLE_TIME_NOTE =
  "A cycle time of 0 is not a time, so it was not recorded: an operation that takes none is " +
  "removed from the plan, not costed at nothing.";

// Whether the estimator declined this row because its formula's cycle was below
// the resolution an estimate is reported to. Read from the fields the backend
// recorded; nothing is compared with a threshold here.
function estimateBelowResolution(operation) {
  const parameters = operation.system_time_parameters || {};
  return (
    operation.system_time_status === "needs_user_input" &&
    parameters.unrounded_cycle_time_minutes != null
  );
}

function systemTimeIsZero(operation) {
  const cycle = systemCycleForChoice(operation);
  return (
    operation.system_time_status === "estimated" &&
    estimatedFor(operation) != null &&
    effectiveType(operation) === estimatedFor(operation) &&
    cycle != null &&
    cycle <= 0
  );
}

// ------------------------------------------------------------------ drilling
// Mirrors PlannedOperation.system_cycle_for_choice: the suggested drilling
// sequence's time is system_suggested_cycle_time, never overwritten; another
// sequence the system offered has its own system-computed time; one it did not
// offer has none.

function sameSteps(a, b) {
  return Array.isArray(a) && Array.isArray(b) && a.length === b.length && a.every((v, i) => v === b[i]);
}

function drillingSteps(operation) {
  return operation.user_drilling_steps || operation.system_drilling_steps || [];
}

function systemCycleForChoice(operation) {
  const chosen = operation.user_drilling_steps;
  if (chosen == null || sameSteps(chosen, operation.system_drilling_steps)) {
    return operation.system_suggested_cycle_time;
  }
  const option = (operation.system_drilling_options || []).find((o) => sameSteps(o.steps, chosen));
  return option ? option.cycle_time_minutes : null;
}

function effectiveType(operation) {
  return operation.user_operation_type || operation.system_suggested_operation;
}

function timeSource(operation) {
  if (operation.user_cycle_time != null) return TIME_SOURCE.USER;
  if (operation.system_time_accepted && systemTimeApplies(operation)) return TIME_SOURCE.SYSTEM;
  return TIME_SOURCE.NEEDS_INPUT;
}

function finalCycle(operation) {
  if (operation.user_cycle_time != null) return operation.user_cycle_time;
  if (operation.system_time_accepted && systemTimeApplies(operation))
    return systemCycleForChoice(operation);
  return null;
}

function finalSetup(operation) {
  if (operation.user_setup_time != null) return operation.user_setup_time;
  if (operation.system_time_accepted && systemTimeApplies(operation))
    return operation.system_suggested_setup_time;
  return null;
}

function isCostable(operation) {
  return (
    operation.user_action !== ACT.REJECTED &&
    Boolean(effectiveType(operation)) &&
    finalCycle(operation) > 0 &&
    inRoute(operation) &&
    !isAsFormed(operation)
  );
}

// ------------------------------------------------------------------ as formed
// Mirrors ManufacturingPlan.is_as_formed: on a decided route that casts or
// forges a blank and then machines it, the backend's `as_formed_feature_types`
// (its blends) are left as formed by default, and a row's own `user_machined`
// overrides that either way. On any other route nothing is left as formed.

function decidedAsFormedTypes() {
  const classification = state.processClassification;
  if (state.planComponentId || !classification || !Array.isArray(classification.as_formed_feature_types)) {
    return null;
  }
  return [...classification.as_formed_feature_types];
}

function asFormedTypes() {
  return state.plan && Array.isArray(state.plan.as_formed_feature_types)
    ? state.plan.as_formed_feature_types
    : null;
}

function isAsFormed(operation) {
  const types = asFormedTypes();
  if (types === null) return false;
  if (operation.user_machined === true) return false;
  if (operation.user_machined === false) return true;
  return types.includes(operation.feature_type || "");
}

function asFormedOperations() {
  if (!state.plan) return [];
  return state.plan.operations.filter(
    (operation) => operation.user_action !== ACT.REJECTED && inRoute(operation) && isAsFormed(operation)
  );
}

// What a cast or forged blank's unmachined features are called: "As cast" or
// "As forged", as the backend named it.
function asFormedLabel() {
  return (state.processClassification && state.processClassification.as_formed_label) || "As formed";
}

// ------------------------------------------------------------------ route
// The processes the engineer's chosen manufacturing route includes, as the
// backend's `plan_processes` reported them; null while no route is decided.
// Mirrors `ManufacturingPlan.in_route`: an operation outside the route is kept
// exactly as it is, but it is not costed and not "missing a time".

// What a freshly created part plan should start with: the route the engineer
// has decided, if any. A component plan opened from an assembly never takes the
// single part's route.
// Stages an engineer may price by time instead of by stage rate, and the hourly
// process their operations are costed as. Mirrors `stage_costing.TIMEABLE_STAGES`
// (a test holds the two equal); the server refuses any other stage anyway. Fit-up
// and weld finishing are timed by the same welds (their tack and finishing
// time), never on their own. Sheet cutting and bending are timed by the cut and
// bend lines the sheet-metal measurement proposes (sheet.js); moulding by the one
// moulding line the measured governing wall proposes, die casting by the one
// die-casting line the measured casting modulus proposes (process.js).
const TIMED_STAGE_PROCESSES = {
  welding: "welding", fit_up: "welding", weld_finishing: "welding", sheet_cutting: "sheet_cutting", bending: "bending",
  moulding: "injection_moulding", die_casting: "die_casting",
};
// What a timed stage's own operations are called and how they get into the plan.
// Display words only: welds are typed by the engineer, cut and bend lines come
// from the measured flat pattern.
const TIMED_STAGE_WORK = {
  welding: { many: "welds", add: `<button type="button" class="secondary tiny add-weld">+ Add weld</button>`, how: "use + Add weld" },
  sheet_cutting: {
    many: "cutting lines",
    add: `<button type="button" class="secondary tiny add-sheet-lines">+ Add from flat pattern</button>`,
    how: "measure the part as sheet metal and add its lines",
  },
  bending: {
    many: "bending lines",
    add: `<button type="button" class="secondary tiny add-sheet-lines">+ Add from flat pattern</button>`,
    how: "measure the part as sheet metal and add its lines",
  },
  moulding: {
    many: "moulding line(s)",
    add: `<button type="button" class="secondary tiny add-moulding-line">+ Add from measured wall</button>`,
    how: "enter the cavities, then + Add from measured wall",
  },
  die_casting: {
    many: "die-casting line(s)",
    add: `<button type="button" class="secondary tiny add-die-casting-line">+ Add from measured casting</button>`,
    how: "enter the cavities, then + Add from measured casting",
  },
};
// The words a timed stage that keeps its material-and-tool line uses: the machine
// its shot time charges, the tool its one-off charge buys and what the rest of a
// shot is. Display words only; the keys mirror `stage_costing._SHOT_WORDS` (a test
// holds them equal).
const SHOT_WORDS = {
  moulding: { machine: "press", tool: "mould", rest: "runner and sprue" },
  die_casting: { machine: "die-casting machine", tool: "die", rest: "biscuit, runners and overflows" },
};
// The timed stages whose time is a part of each weld's time rather than welds of
// their own, and what that part is called. Display words only; the keys mirror
// `stage_costing.TIMED_ONLY_WITH` (a test holds them equal).
const TIMED_IN_WELDS = { fit_up: "each weld's tack time", weld_finishing: "each weld's finishing time" };

function stagePricing(stageId) {
  return ((state.stageInputs || {})[stageId] || {}).pricing === "timed" ? "timed" : "stage_rate";
}

// One stage's inputs are a mass, a yield, a tool life and a pricing choice; changing one
// keeps the others. A stage with neither is removed, so "not entered" is never sent as 0.
function setStageInput(stageId, field, value) {
  state.stageInputs = state.stageInputs || {};
  const next = { ...(state.stageInputs[stageId] || {}) };
  if (value === null || value === undefined) delete next[field];
  else next[field] = value;
  if (Object.keys(next).length) state.stageInputs[stageId] = next;
  else delete state.stageInputs[stageId];
}

// The decided route's stages the engineer chose to price by time.
function timedStages() {
  const classification = state.processClassification;
  const stages = classification && classification.route ? classification.route.stages : [];
  return stages.filter((stage) => TIMED_STAGE_PROCESSES[stage.stage] && stagePricing(stage.stage) === "timed");
}

function decidedRouteProcesses() {
  const classification = state.processClassification;
  if (state.planComponentId || !classification || !Array.isArray(classification.plan_processes)) {
    return null;
  }
  // A timed stage is costed through its operations, so its process is in the
  // route like a machining stage's — what /cost/cad-part applies on the server.
  const processes = [...classification.plan_processes];
  timedStages().forEach((stage) => {
    const process = TIMED_STAGE_PROCESSES[stage.stage];
    if (!processes.includes(process)) processes.push(process);
  });
  return processes;
}

function routeProcesses() {
  return state.plan && Array.isArray(state.plan.route_processes) ? state.plan.route_processes : null;
}

function inRoute(operation) {
  const processes = routeProcesses();
  return processes === null || processes.includes(effectiveType(operation) || "");
}

function outOfRouteOperations() {
  if (!state.plan) return [];
  return state.plan.operations.filter(
    (operation) => operation.user_action !== ACT.REJECTED && !inRoute(operation)
  );
}

// ------------------------------------------------------------------ setups
// The same three-branch resolution the backend uses for a setup's time, so the
// table and the cost can never disagree about what is committed.

function setupsOf() {
  if (!state.plan) return [];
  return [...(state.plan.setups || [])].sort((a, b) => a.sequence_position - b.sequence_position);
}

function setupById(id) {
  return (state.plan ? state.plan.setups || [] : []).find((s) => s.setup_id === id) || null;
}

function setupOf(operation) {
  return operation.user_setup_id || operation.system_setup_id;
}

function setupTime(setup) {
  if (setup.user_setup_time_minutes != null) return setup.user_setup_time_minutes;
  if (setup.system_setup_time_accepted && setup.system_setup_time_minutes != null)
    return setup.system_setup_time_minutes;
  return null;
}

function setupTimeSource(setup) {
  if (setup.user_setup_time_minutes != null) return TIME_SOURCE.USER;
  if (setup.system_setup_time_accepted && setup.system_setup_time_minutes != null)
    return TIME_SOURCE.SYSTEM;
  return TIME_SOURCE.NEEDS_INPUT;
}

function operationsInSetup(setupId) {
  if (!state.plan) return [];
  return state.plan.operations
    .filter((o) => o.user_action !== ACT.REJECTED && setupOf(o) === setupId)
    .sort((a, b) => a.sequence_position - b.sequence_position);
}

function activeOperations() {
  if (!state.plan) return [];
  const order = new Map(setupsOf().map((s, index) => [s.setup_id, index]));
  return state.plan.operations
    .filter(
      (operation) =>
        operation.user_action !== ACT.REJECTED && inRoute(operation) && !isAsFormed(operation)
    )
    .sort(
      (a, b) =>
        (order.get(setupOf(a)) ?? 1e6) - (order.get(setupOf(b)) ?? 1e6) ||
        a.sequence_position - b.sequence_position
    );
}

// ------------------------------------------------------------------ rendering

// Which plan this table is editing. Blank for a standalone part; named when an
// assembly component's plan has been opened here, because editing the wrong
// component's routing is otherwise completely silent.
function renderPlanScope() {
  const banner = $("plan-scope");
  if (!banner) return;
  const componentId = state.planComponentId;
  if (!componentId || !state.assemblyPlan) {
    banner.classList.add("hidden");
    banner.innerHTML = "";
    return;
  }
  const entry = (state.assemblyPlan.component_plans || []).find(
    (item) => item.definition_id === componentId
  );
  banner.classList.remove("hidden");
  banner.innerHTML = `Editing the manufacturing plan for
    <strong>${escapeHtml(entry ? entry.component_name : componentId)}</strong>, a component of
    ${escapeHtml(state.assemblyPlan.assembly_name || "this assembly")}. Its setups are its own —
    no other component shares them.
    <button type="button" id="close-component-plan" class="secondary tiny">Close</button>`;
  const close = $("close-component-plan");
  if (close) {
    close.addEventListener("click", () => {
      state.plan = null;
      state.planComponentId = null;
      renderPlan();
    });
  }
}

function renderPlan() {
  const body = $("ops-body");
  const operations = activeOperations();
  renderPlanScope();
  const stageRows = routeStageRows();

  if (!operations.length && !setupsOf().length && !(stageRows && (stageRows.before.length || stageRows.after.length))) {
    body.innerHTML = "";
    $("ops-note").textContent =
      "No operations yet. Suggest them from the recognized features, or add one by hand — " +
      "costing works either way.";
    $("ops-uncosted").classList.add("hidden");
    $("plan-impact").classList.add("hidden");
    $("use-all-estimates").classList.add("hidden");
    renderSequence([]);
    renderApproachProposal();
    return;
  }

  // Rows are grouped under their setup, because that grouping is what decides
  // how often setup time is charged. A flat list would hide the one thing this
  // table now exists to show.
  const rows = [];
  if (stageRows) rows.push(...stageRows.before);
  const machinesNothing = Array.isArray(routeProcesses()) && routeProcesses().length === 0;
  setupsOf().forEach((setup) => {
    const members = operationsInSetup(setup.setup_id).filter((o) => inRoute(o) && !isAsFormed(o));
    // A route with no machining stage holds no setup's work; an empty setup band
    // there only suggests fixturing nobody does. It stays in the plan, unshown.
    if (!members.length && machinesNothing) return;
    rows.push(setupHeaderRow(setup));
    if (!members.length) {
      rows.push(
        `<tr class="setup-empty"><td colspan="8">No operations in this setup yet — move one in,
          or remove the setup.</td></tr>`
      );
    }
    members.forEach((operation) => rows.push(planRow(operation)));
  });
  if (stageRows) rows.push(...stageRows.after);

  // Operations the chosen route leaves out, kept below rather than deleted, so
  // switching the route back — or changing a row's process — restores them as
  // they were, times and edits included.
  const outside = outOfRouteOperations();
  if (outside.length) {
    // Folded away by default: they are not part of the chosen route, and shown
    // in full they made the plan look as if choosing a route had changed nothing.
    // Still in the page and one click from view, never removed.
    rows.push(
      `<tr class="setup-empty parked-head"><td colspan="8"><strong>Not in this route</strong> — ` +
        `${outside.length} operation${outside.length === 1 ? "" : "s"} kept but not costed, ` +
        `because the chosen route does not include their process. Switch the route back, or ` +
        `change a row's process to one the route includes, to bring it back. ` +
        `<button type="button" class="secondary tiny" id="toggle-parked">` +
        `${state.showParked ? "Hide" : "Show"} ${outside.length}</button></td></tr>`
    );
    outside.forEach((operation) =>
      rows.push(planRow(operation).replace(/<tr\b/g, '<tr data-parked="1"'))
    );
  }

  // On a cast or forged route, what the blank leaves as formed: kept below and
  // not costed, each one a click from being machined after all.
  const formed = asFormedOperations();
  if (formed.length) {
    rows.push(
      `<tr class="setup-empty"><td colspan="8"><strong>${escapeHtml(asFormedLabel())} — not ` +
        `machined</strong> — ${formed.length} operation${formed.length === 1 ? "" : "s"} on ` +
        `features the blank is formed with (its fillets and chamfers by default), kept but not ` +
        `costed. Use <em>Machine it</em> on any that are cut after all, or <em>` +
        `${escapeHtml(asFormedLabel())}</em> on a row above to leave it unmachined.</td></tr>`
    );
    formed.forEach((operation) => rows.push(planRow(operation)));
  }

  body.innerHTML = rows.join("");
  body.classList.toggle("parked-collapsed", !state.showParked);
  body.querySelectorAll("button.add-weld").forEach((button) => button.addEventListener("click", addWeld));
  const toggle = $("toggle-parked");
  if (toggle) {
    toggle.addEventListener("click", () => {
      state.showParked = !state.showParked;
      renderPlan();
    });
  }
  renderPlanRoute();
  wirePlanRows();
  wireSetupRows();
  renderSequence(operations);

  const estimable = operations.filter(
    (operation) => systemTimeApplies(operation) && !operation.system_time_accepted
  );
  $("use-all-estimates").classList.toggle("hidden", estimable.length === 0);

  const processes = Object.keys((state.rateSet && state.rateSet.operations) || {});
  $("ops-note").textContent = processes.length
    ? `Priced by this rate set: ${processes.join(", ")}. Click a row to see why the operation ` +
      "was suggested and how its time was worked out."
    : "This rate set prices no operations, so operations cannot be costed.";

  refreshUncostedNote();
  refreshPlanImpact();
  renderApproachProposal();

  // An edit here changes the component's own plan, so its summary has to be
  // re-read. Guarded forward, the way app.js guards its calls into impact.js:
  // assembly.js is loaded after this file.
  if (state.planComponentId && typeof renderComponentPlanDetail === "function") {
    // Both, not one: the status column and the detail panel read the same plan,
    // and refreshing only the panel left the table contradicting it.
    renderComponentPlans();
    renderComponentPlanDetail(state.planComponentId);
  }
}

// The rate a non-machining stage will be priced at, read from the selected rate
// set as published, and the mass it is charged on. Nothing is worked out here.
function stageRateText(stage) {
  const rateSet = state.rateSet;
  const rate = rateSet && rateSet.stage_rates ? rateSet.stage_rates[stage.stage] : null;
  const currency = rateSet ? rateSet.currency : "INR";
  if (!rate) {
    return `<span class="warning-inline">no rate in ${
      rateSet ? `${escapeHtml(rateSet.name)} v${escapeHtml(rateSet.version)}` : "the selected rate set"
    } — this route cannot be costed until one is published</span>`;
  }
  const parts = [];
  if (rate.unit_rate !== null && rate.unit_rate !== undefined) {
    parts.push(`${money(rate.unit_rate, currency)} ${rate.unit_basis === "per_kg" ? "per kg" : "per piece"}`);
  }
  if (rate.batch_charge) parts.push(`${money(rate.batch_charge, currency)} per batch`);
  const entered = ((state.stageInputs || {})[stage.stage] || {}).mass_kg;
  const enteredYield = ((state.stageInputs || {})[stage.stage] || {}).yield_percent;
  const enteredToolLife = ((state.stageInputs || {})[stage.stage] || {}).amortisation_quantity;
  const toolLife =
    rate.batch_charge && enteredToolLife !== undefined
      ? ` · one-off charge amortised over ${number(enteredToolLife, 0)} pieces (entered) — the estimate states the share charged`
      : "";
  const mass =
    rate.unit_basis === "per_kg"
      ? (entered !== undefined
          ? ` · on ${number(entered, 3)} kg per part (entered)`
          : " · on a mass you enter on the route card, or else the casting/forging blank's or the CAD model's — the estimate says which") +
        (enteredYield !== undefined
          ? ` · at a yield of ${number(enteredYield, 2)}% (entered) — the estimate states the mass charged`
          : "")
      : "";
  return `<span class="muted">${parts.join(" + ")}${mass}${toolLife}</span>`;
}

// The decided route's non-machining stages, as rows of the table in route
// order: those before the first machining stage go above the setups, the rest
// below. They are not operations — a stage rate prices each one, so a row has
// no setup, no cycle time and no feature, and nothing in it is costed here or
// counted by the setup and cycle totals. Null when no route is decided.
function routeStageRows() {
  const classification = state.processClassification;
  if (state.planComponentId || routeProcesses() === null || !classification || !classification.route) {
    return null;
  }
  const stages = classification.route.stages;
  const timed = (stage) => !stage.process_type && stagePricing(stage.stage) === "timed" && TIMED_STAGE_PROCESSES[stage.stage];
  // A timed stage whose time is part of each weld's (fit-up, weld finishing)
  // heads no operations of its own; welding does.
  const heads = (stage) => timed(stage) && !TIMED_IN_WELDS[stage.stage];
  // Operations are listed where the route's first operation-costed stage is: a
  // machining stage, or a stage the engineer chose to price by time.
  const firstOperations = stages.findIndex((stage) => stage.process_type || heads(stage));
  // A timed stage heads its own operations, so it goes above them.
  let cut = firstOperations === -1 ? stages.length : firstOperations;
  if (cut < stages.length && heads(stages[cut])) cut += 1;
  const row = (stage) => {
    const position = stages.indexOf(stage) + 1;
    const band = timed(stage) && TIMED_IN_WELDS[stage.stage]
      ? `<span class="pill pill-ok">priced by time — ${escapeHtml(TIMED_IN_WELDS[stage.stage])}, ` +
        `in the welds ${position - 1 < cut ? "below" : "above"}</span>`
      : timed(stage)
      ? `<span class="pill pill-ok">priced by time — its ${
          escapeHtml((TIMED_STAGE_WORK[stage.stage] || TIMED_STAGE_WORK.welding).many)
        } are operations ${position - 1 < cut ? "below" : "above"}</span>` +
        (TIMED_STAGE_WORK[stage.stage] || TIMED_STAGE_WORK.welding).add
      : `<span class="pill pill-off">route stage — stage rate, no time</span>${stageRateText(stage)}`;
    return (
      `<tr class="setup-empty route-stage-row" data-stage="${escapeHtml(stage.stage)}"><td colspan="8">` +
      `<div class="setup-band"><span class="seq-cell">Step ${position} of ${stages.length}</span>` +
      `<strong>${escapeHtml(stage.label)}</strong>${band}</div></td></tr>`
    );
  };
  const shown = (stage) => !stage.process_type;
  return {
    before: stages.slice(0, cut).filter(shown).map(row),
    after: stages.slice(cut).filter(shown).map(row),
  };
}

// The stages of the engineer's chosen route, in order, above the table. A
// machining stage says how many operations of its process the plan holds; any
// other stage says plainly that nothing here can price it. Read from the
// classification the backend returned — this decides nothing.
function renderPlanRoute() {
  const strip = $("plan-route");
  if (!strip) return;
  const classification = state.processClassification;
  if (state.planComponentId || routeProcesses() === null || !classification) {
    strip.classList.add("hidden");
    strip.innerHTML = "";
    return;
  }
  const route = classification.route;
  const stages = route ? route.stages : [];
  const counted = activeOperations();
  const items = stages.map((stage) => {
    if (!stage.process_type && TIMED_STAGE_PROCESSES[stage.stage] && stagePricing(stage.stage) === "timed") {
      const process = TIMED_STAGE_PROCESSES[stage.stage];
      const count = counted.filter((operation) => effectiveType(operation) === process).length;
      const work = TIMED_STAGE_WORK[stage.stage];
      if (work && process !== "welding") {
        return (
          `<li>${escapeHtml(stage.label)} <span class="pill pill-ok">priced by time — hourly rate</span> ` +
          `<span class="muted">${count ? `${count} of its ${escapeHtml(work.many)} below` : `none yet — ${escapeHtml(work.how)}`}</span></li>`
        );
      }
      const welds = `${count} weld${count === 1 ? "" : "s"}`;
      if (TIMED_IN_WELDS[stage.stage]) {
        return (
          `<li>${escapeHtml(stage.label)} <span class="pill pill-ok">priced by time — ` +
          `${escapeHtml(TIMED_IN_WELDS[stage.stage])}, hourly rate</span> ` +
          `<span class="muted">${count ? `in the ${welds} below` : "no welds yet — add them on the welding step"}</span></li>`
        );
      }
      return (
        `<li>${escapeHtml(stage.label)} <span class="pill pill-ok">priced by time — hourly rate</span> ` +
        `<span class="muted">${count ? `${welds} below` : "no welds yet — use + Add weld"}</span></li>`
      );
    }
    if (!stage.process_type) {
      const formed = asFormedTypes() !== null && stage === stages[0] ? asFormedOperations().length : 0;
      return (
        `<li>${escapeHtml(stage.label)} <span class="pill pill-off">priced from stage rates</span> ` +
        stageRateText(stage) +
        (formed ? ` <span class="muted">· leaves ${formed} feature${formed === 1 ? "" : "s"} unmachined below</span>` : "") +
        `</li>`
      );
    }
    const count = counted.filter((operation) => effectiveType(operation) === stage.process_type).length;
    return (
      `<li>${escapeHtml(stage.label)} <span class="pill pill-ok">machining — hourly rates</span> ` +
      (count
        ? `<span class="muted">${count} operation${count === 1 ? "" : "s"} below</span>`
        : `<span class="muted">no operations yet — add one with + Add operation</span>`) +
      "</li>"
    );
  });
  strip.innerHTML =
    `<strong>Route:</strong> ${escapeHtml(route ? route.label : "unknown")}` +
    (items.length
      ? `<ol class="sequence-list">${items.join("")}</ol>`
      : `<p class="muted">No manufacturing stages in this route, so no operation below is costed.</p>`);
  strip.classList.remove("hidden");
}

function setupHeaderRow(setup) {
  const id = escapeHtml(setup.setup_id);
  const members = operationsInSetup(setup.setup_id).filter((o) => inRoute(o) && !isAsFormed(o));
  const costable = members.filter(isCostable).length;
  const source = setupTimeSource(setup);
  const committed = setupTime(setup);

  // A setup created by applying the approach proposal says so, because its
  // evidence is the geometry rather than the one-setup assumption.
  const grouping =
    setup.origin === "user"
      ? `<span class="pill pill-ok">User grouping</span>`
      : `<span class="pill pill-off" title="${escapeHtml(setup.system_grouping_reason || "")}">
           ${setup.system_grouping === "approach_direction" ? "Approach grouping" : "System grouping"}
           · ${escapeHtml(setup.system_grouping_confidence || "low")} confidence</span>`;

  // The estimate is shown as a placeholder, never as the field's value — the
  // same rule the operation times follow.
  const placeholder =
    setup.system_setup_time_minutes != null ? `${setup.system_setup_time_minutes} est.` : "enter";
  const value = setup.user_setup_time_minutes != null ? String(setup.user_setup_time_minutes) : "";
  const needsInput = source === TIME_SOURCE.NEEDS_INPUT;

  const useEstimate =
    needsInput && setup.system_setup_time_minutes != null
      ? `<button type="button" class="secondary tiny setup-use-est" data-id="${id}">Use estimate</button>`
      : "";

  const badge =
    source === TIME_SOURCE.USER
      ? `<span class="pill pill-ok">User value</span>`
      : source === TIME_SOURCE.SYSTEM
        ? `<span class="pill pill-sys">System estimate</span>`
        : `<span class="pill pill-off">Needs input</span>`;

  // One cell across the table: a setup heads the operations under it rather
  // than being one of them, and its controls need widths of their own.
  return `<tr class="setup-row" data-setup="${id}">
      <td colspan="8">
        <div class="setup-band">
          <span class="num seq-cell">${setup.sequence_position}
            <span class="seq-buttons">
              <button type="button" class="secondary tiny setup-up" data-id="${id}" title="Move setup earlier">↑</button>
              <button type="button" class="secondary tiny setup-down" data-id="${id}" title="Move setup later">↓</button>
            </span>
          </span>
          <span class="setup-identity">
            <input class="setup-name" data-id="${id}" value="${escapeHtml(setup.name)}">
            <span class="muted setup-meta">${members.length} operation(s), ${costable} costable
              ${setup.process_context ? `· ${escapeHtml(setup.process_context)}` : ""}</span>
          </span>
          <span class="setup-timing">
            <label class="setup-time-label">setup
              <input class="setup-time ${needsInput ? "needs-input" : ""}" data-id="${id}"
                type="number" min="0" step="any" value="${escapeHtml(value)}"
                placeholder="${escapeHtml(placeholder)}">
            </label>
            ${badge}
            ${useEstimate}
          </span>
          <span class="setup-grouping">${grouping}</span>
          <button type="button" class="secondary tiny setup-remove" data-id="${id}"
            ${members.length ? "disabled title=\"Move its operations out first\"" : ""}>Remove</button>
        </div>
      </td>
    </tr>`;
}

// Moving work between fixturings is a real manufacturing decision with a real
// cost, so it is an explicit choice on the row rather than something inferred.
function setupChoiceCell(operation) {
  const current = setupOf(operation);
  const options = setupsOf()
    .map(
      (setup) =>
        `<option value="${escapeHtml(setup.setup_id)}"${setup.setup_id === current ? " selected" : ""}>` +
        `${escapeHtml(setup.name)}</option>`
    )
    .join("");
  const moved = operation.user_setup_id && operation.user_setup_id !== operation.system_setup_id;
  const wasIn = moved ? setupById(operation.system_setup_id) : null;
  return (
    `<select class="op-setup-choice" data-id="${escapeHtml(operation.operation_id)}">${options}</select>` +
    (wasIn ? ` <span class="was">was ${escapeHtml(wasIn.name)}</span>` : "")
  );
}

function timeCell(operation, which) {
  const source = timeSource(operation);
  const systemValue =
    which === "setup" ? operation.system_suggested_setup_time : systemCycleForChoice(operation);
  const userValue = which === "setup" ? operation.user_setup_time : operation.user_cycle_time;
  const applies = systemTimeApplies(operation);

  // The placeholder shows the system's estimate without adopting it, so an
  // empty box can never be mistaken for a committed value.
  const placeholder = applies && systemValue != null ? `${systemValue} est.` : "enter";
  const value = userValue != null ? String(userValue) : "";
  const cls = source === TIME_SOURCE.NEEDS_INPUT ? "needs-input" : "";
  return (
    `<input class="op-${which} ${cls}" type="number" min="0" step="any" ` +
    `value="${escapeHtml(value)}" placeholder="${escapeHtml(placeholder)}" ` +
    `data-id="${escapeHtml(operation.operation_id)}">`
  );
}

function sourceCell(operation) {
  const source = timeSource(operation);
  if (source === TIME_SOURCE.USER) {
    return `<span class="pill pill-ok">User value</span>`;
  }
  if (source === TIME_SOURCE.SYSTEM) {
    return `<span class="pill pill-sys">System estimate</span>`;
  }
  if (systemTimeApplies(operation)) {
    return (
      `<span class="pill pill-off">Needs input</span> ` +
      `<button type="button" class="secondary tiny use-est" data-id="${escapeHtml(
        operation.operation_id
      )}">Use estimate</button>`
    );
  }
  return `<span class="pill pill-off">Needs input</span>`;
}

// How the hole is opened up, smallest drill first. The options and their times
// are the backend's (`system_drilling_options`); the suggested one is marked.
// Shown only for a drilling row that has them.
function drillingChoice(operation) {
  const options = operation.system_drilling_options || [];
  if (effectiveType(operation) !== "drilling" || !options.length) return "";
  const chosen = drillingSteps(operation);
  const current = options.find((option) => sameSteps(option.steps, chosen));
  // Compact on the row (the routing row is one line); the full description is
  // the tooltip and the option's own title.
  const chain = (steps) => steps.map((d) => `Ø${d}`).join("→");
  return (
    `<select class="op-drill" data-id="${escapeHtml(operation.operation_id)}" ` +
    `style="flex: 0 0 auto; max-width: 135px" ` +
    `title="${escapeHtml(
      `How this hole is drilled, smallest drill first${current ? `: ${current.label}` : ""}`
    )}">` +
    options
      .map(
        (option, index) =>
          `<option value="${index}" title="${escapeHtml(option.label)}"` +
          `${sameSteps(option.steps, chosen) ? " selected" : ""}>` +
          `${escapeHtml(chain(option.steps))} · ${escapeHtml(String(option.cycle_time_minutes))} min` +
          `${option.suggested ? " (suggested)" : ""}</option>`
      )
      .join("") +
    // No "was …" note beside it: the row is one line, and the suggested option
    // is already marked "(suggested)" in the list and named in Details.
    `</select>`
  );
}

// On a cast or forged route only: move a row between machined and as formed.
function formedToggle(operation) {
  if (asFormedTypes() === null || !inRoute(operation)) return "";
  const id = escapeHtml(operation.operation_id);
  return isAsFormed(operation)
    ? `<button type="button" class="secondary tiny op-formed" data-id="${id}" data-machined="true" ` +
        `title="This feature is cut after all: cost its machining">Machine it</button>`
    : `<button type="button" class="secondary tiny op-formed" data-id="${id}" data-machined="false" ` +
        `title="The blank is formed with this: do not cost machining it">${escapeHtml(asFormedLabel())}</button>`;
}

function planRow(operation) {
  const id = escapeHtml(operation.operation_id);
  const chosen = effectiveType(operation);
  const edited = operation.user_operation_type != null;
  const processes = planProcessChoices(operation);

  // Process and name on one line. The full name is also the input's tooltip,
  // because a narrower field shows less of a long description.
  const operationCell =
    `<div class="op-cell">` +
    `<select class="op-process" data-id="${id}">` +
    processes
      .map(
        (option) =>
          `<option value="${escapeHtml(option)}"${option === chosen ? " selected" : ""}>` +
          `${escapeHtml(option)}</option>`
      )
      .join("") +
    `</select>` +
    `<input class="op-name" data-id="${id}" value="${escapeHtml(operation.operation_name)}"` +
    ` title="${escapeHtml(operation.operation_name)}">` +
    (edited && operation.system_suggested_operation
      ? `<span class="was">was ${escapeHtml(operation.system_suggested_operation)}</span>`
      : "") +
    drillingChoice(operation) +
    `</div>`;

  // Time confidence, not operation confidence: this column sits beside the
  // times, and a confident operation can still have a weak time.
  const confidence = systemTimeApplies(operation)
    ? `<span class="conf conf-${escapeHtml(operation.system_time_confidence)}">` +
      `${escapeHtml(operation.system_time_confidence)}</span>`
    : `<span class="muted">—</span>`;

  const featureCell =
    chosen === "welding" && operation.weld
      ? weldCell(operation)
      : operation.feature_ids.length
        ? `<span class="mono feature-link" data-feature="${escapeHtml(operation.feature_ids[0])}">` +
          `${escapeHtml(operation.feature_ids[0])}</span>`
        : `<span class="muted">—</span>`;

  return `<tr class="plan-row" data-id="${id}">
      <td class="num seq-cell">${operation.sequence_position}
        <div class="seq-buttons">
          <button type="button" class="secondary tiny move-up" data-id="${id}" title="Move up">↑</button>
          <button type="button" class="secondary tiny move-down" data-id="${id}" title="Move down">↓</button>
        </div>
      </td>
      <td>${operationCell}</td>
      <td>${featureCell}</td>
      <td class="num">${timeCell(operation, "cycle")}</td>
      <td>${setupChoiceCell(operation)}</td>
      <td>${sourceCell(operation)}</td>
      <td>${confidence}</td>
      <td class="row-actions">
        <button type="button" class="secondary tiny op-details" data-id="${id}"
          aria-expanded="false" title="Why this operation, its rule, its parameters and its provenance">Details</button>
        ${formedToggle(operation)}
        <button type="button" class="secondary tiny remove-op" data-id="${id}">Remove</button>
      </td>
    </tr>
    <tr class="evidence-row hidden"><td colspan="8">${planExplanation(operation)}</td></tr>`;
}

function planExplanation(operation) {
  const parts = [];
  if (operation._reason) {
    parts.push(
      `<strong>Why this operation:</strong> ${escapeHtml(operation._reason)}` +
        (operation.system_suggestion_rule
          ? ` (<code>${escapeHtml(operation.system_suggestion_rule)}</code>)`
          : "")
    );
  }
  if (operation.system_time_status === "estimated") {
    parts.push(
      `<strong>Estimated cycle:</strong> ${operation.system_suggested_cycle_time} min` +
        (operation.system_drilling_steps && operation.system_drilling_steps.length > 1
          ? ` for ${escapeHtml(operation.system_drilling_steps.map((d) => `Ø${d}`).join(" → "))}`
          : "") +
        (operation.user_drilling_steps != null
          ? ` · <strong>you chose</strong> ${escapeHtml(
              operation.user_drilling_steps.map((d) => `Ø${d}`).join(" → ")
            )}`
          : "") +
        ` · ` +
        `<strong>setup:</strong> ${operation.system_suggested_setup_time} min · ` +
        `<strong>method:</strong> <code>${escapeHtml(operation.system_time_method)}</code>`
    );
    if (operation.system_time_profile_id) {
      parts.push(
        `<strong>Assumptions from:</strong> ${escapeHtml(operation.system_time_profile_name)} ` +
          `<span class="mono">${escapeHtml(operation.system_time_profile_id)}</span> ` +
          `v${escapeHtml(operation.system_time_profile_version)} — a published version, so this ` +
          `prediction stays explainable even after the profile is revised.`
      );
    }
    if (operation.system_time_evidence.length) {
      parts.push(
        `<strong>Evidence:</strong><ul>` +
          operation.system_time_evidence.map((line) => `<li>${escapeHtml(line)}</li>`).join("") +
          `</ul>`
      );
    }
    if (operation.system_time_assumptions.length) {
      parts.push(
        `<strong>Assumptions:</strong><ul>` +
          operation.system_time_assumptions.map((line) => `<li>${escapeHtml(line)}</li>`).join("") +
          `</ul>`
      );
    }
    if (systemTimeIsZero(operation)) {
      parts.push(
        `<p class="provenance">${escapeHtml(ZERO_SYSTEM_TIME_NOTE)}</p>`
      );
    } else if (!systemTimeApplies(operation)) {
      parts.push(
        `<p class="provenance">This estimate was for ` +
          `${escapeHtml(operation.system_suggested_operation)}. You changed the operation to ` +
          `${escapeHtml(effectiveType(operation))}, so it no longer applies — enter a time for ` +
          `the process you chose. The original estimate is still recorded.</p>`
      );
    }
  } else {
    parts.push(
      `<strong>No time estimated.</strong> ${escapeHtml(operation.system_time_reason)}`
    );
  }
  return parts.join(" ");
}

function planProcessChoices(operation) {
  const priced = Object.keys((state.rateSet && state.rateSet.operations) || {});
  const merged = [...priced];
  [operation.system_suggested_operation, operation.user_operation_type].forEach((option) => {
    if (option && !merged.includes(option)) merged.push(option);
  });
  return merged;
}

// Two levels: the setups in their order, and each setup's operations in theirs.
function renderSequence(operations) {
  const list = $("sequence-list");
  if (!operations.length) {
    list.innerHTML = `<li class="muted">No operations yet.</li>`;
    return;
  }
  list.innerHTML = setupsOf()
    .map((setup) => {
      const members = operationsInSetup(setup.setup_id).filter((o) => inRoute(o) && !isAsFormed(o));
      const time = setupTime(setup);
      const inner = members.length
        ? `<ol class="sequence-ops">` +
          members
            .map(
              (operation) =>
                `<li>${escapeHtml(effectiveType(operation) || "—")}` +
                (operation.feature_ids.length
                  ? ` <span class="muted mono">${escapeHtml(operation.feature_ids[0])}</span>`
                  : ` <span class="muted">(added by hand)</span>`) +
                `</li>`
            )
            .join("") +
          `</ol>`
        : `<div class="muted">empty</div>`;
      return (
        `<li><strong>${escapeHtml(setup.name)}</strong> ` +
        `<span class="muted">setup ${time == null ? "not set" : `${number(time, 2)} min`}, ` +
        `charged once</span>${inner}</li>`
      );
    })
    .join("");
}

// ------------------------------------------------------------------ editing

function operationById(id) {
  return state.plan ? state.plan.operations.find((o) => o.operation_id === id) : null;
}

// Positions are per setup: an operation's number is its place in its own
// fixturing, not in the plan as a whole.
function renumber() {
  setupsOf().forEach((setup) => {
    operationsInSetup(setup.setup_id).forEach((operation, index) => {
      operation.sequence_position = index + 1;
    });
  });
}

/** Show or hide one operation's explanation, and say which state it is in. */
function toggleEvidence(row) {
  if (!row || !row.nextElementSibling) return;
  const shown = row.nextElementSibling.classList.toggle("hidden") === false;
  const button = row.querySelector(".op-details");
  if (button) {
    button.setAttribute("aria-expanded", String(shown));
    button.textContent = shown ? "Hide" : "Details";
  }
}

function wirePlanRows() {
  const body = $("ops-body");

  body.querySelectorAll("tr.plan-row").forEach((row) => {
    row.addEventListener("click", (event) => {
      if (event.target.closest("button, select, input")) return;
      toggleEvidence(row);
    });
  });

  // The row click has always revealed the explanation; nothing said so. The
  // button is the same action with a label on it.
  body.querySelectorAll(".op-details").forEach((button) =>
    button.addEventListener("click", (event) => {
      event.stopPropagation();
      toggleEvidence(button.closest("tr.plan-row"));
    })
  );

  // Selecting an operation identifies the feature that caused it, on the model.
  body.querySelectorAll(".feature-link").forEach((link) =>
    link.addEventListener("click", (event) => {
      event.stopPropagation();
      const feature = (state.features ? state.features.features : []).find(
        (item) => item.feature_id === link.dataset.feature
      );
      if (feature && typeof selectFeature === "function") selectFeature(feature, { scroll: true });
    })
  );

  body.querySelectorAll(".op-process").forEach((select) =>
    select.addEventListener("change", () => {
      const operation = operationById(select.dataset.id);
      const chosen = select.value;
      if (chosen === operation.system_suggested_operation) {
        // Picking what was suggested is an acceptance, not a correction.
        operation.user_operation_type = null;
        operation.user_action = ACT.ACCEPTED;
      } else {
        operation.user_operation_type = chosen;
        operation.user_action = ACT.EDITED;
        // The estimate was for the old process and must not carry over.
        operation.system_time_accepted = false;
      }
      // A line turned into a weld is described like one, starting blank.
      if (chosen === "welding" && !operation.weld) {
        operation.weld = { weld_type: "fillet", process: "mig", length_mm: null, size_mm: null };
      }
      renderPlan();
    })
  );

  // A different drilling sequence is a different amount of work: the earlier
  // acceptance does not carry over, exactly as with a change of process. The
  // suggestion stays in system_drilling_steps; picking it again records no choice.
  body.querySelectorAll(".op-drill").forEach((select) =>
    select.addEventListener("change", () => {
      const operation = operationById(select.dataset.id);
      const option = (operation.system_drilling_options || [])[Number(select.value)];
      if (!option) return;
      if (sameSteps(option.steps, operation.system_drilling_steps)) {
        operation.user_drilling_steps = null;
        if (operation.user_operation_type == null && operation.user_action === ACT.EDITED) {
          operation.user_action = ACT.ACCEPTED;
        }
      } else {
        operation.user_drilling_steps = [...option.steps];
        if (operation.user_action === ACT.PENDING || operation.user_action === ACT.ACCEPTED) {
          operation.user_action = ACT.EDITED;
        }
      }
      operation.system_time_accepted = false;
      renderPlan();
    })
  );

  // The engineer's answer to "is this cut, or left as formed?", stored beside the
  // default. Choosing what the default already says records no choice.
  body.querySelectorAll(".op-formed").forEach((button) =>
    button.addEventListener("click", (event) => {
      event.stopPropagation();
      const operation = operationById(button.dataset.id);
      const machined = button.dataset.machined === "true";
      const byDefault = (asFormedTypes() || []).includes(operation.feature_type || "");
      operation.user_machined = machined === !byDefault ? null : machined;
      renderPlan();
    })
  );

  body.querySelectorAll(".op-name").forEach((input) =>
    input.addEventListener("input", () => {
      operationById(input.dataset.id).operation_name = input.value;
    })
  );

  // Describing a weld re-estimates its time on the server; a blank length or
  // size is "not entered", and the estimate then says what is missing.
  body.querySelectorAll(".weld-field").forEach((field) =>
    field.addEventListener("change", () => {
      const operation = operationById(field.dataset.id);
      const raw = field.value.trim();
      const value = field.classList.contains("weld-num") ? (raw === "" ? null : Number(raw)) : raw;
      operation.weld = { ...operation.weld, [field.dataset.field]: value };
      estimateWeld(operation);
    })
  );

  ["setup", "cycle"].forEach((which) =>
    body.querySelectorAll(`.op-${which}`).forEach((input) =>
      input.addEventListener("input", () => {
        const operation = operationById(input.dataset.id);
        const raw = input.value.trim();
        const field = which === "setup" ? "user_setup_time" : "user_cycle_time";
        operation[field] = raw === "" ? null : Number(raw);
        // A zero setup is a decision; a zero cycle is not a time (see
        // ZERO_CYCLE_TIME_NOTE), so it is not kept as the engineer's value.
        const zeroCycle = which === "cycle" && raw !== "" && !(Number(raw) > 0);
        if (zeroCycle) operation.user_cycle_time = null;
        input.title = zeroCycle ? ZERO_CYCLE_TIME_NOTE : "";
        operation._zeroCycleTyped = zeroCycle;
        if (operation.user_action === ACT.PENDING || operation.user_action === ACT.ACCEPTED) {
          operation.user_action = ACT.EDITED;
        }
        refreshUncostedNote();
        input.classList.toggle("needs-input", timeSource(operation) === TIME_SOURCE.NEEDS_INPUT);
      })
    )
  );

  body.querySelectorAll(".use-est").forEach((button) =>
    button.addEventListener("click", () => {
      const operation = operationById(button.dataset.id);
      operation.system_time_accepted = true;
      operation.user_action = ACT.ACCEPTED;
      renderPlan();
    })
  );

  body.querySelectorAll(".remove-op").forEach((button) =>
    button.addEventListener("click", () => {
      const operation = operationById(button.dataset.id);
      if (operation.origin === "user") {
        // Nothing was predicted for a hand-added line, so there is nothing to keep.
        state.plan.operations = state.plan.operations.filter(
          (o) => o.operation_id !== operation.operation_id
        );
      } else {
        // Keep it, marked rejected: "suggested, and the engineer removed it" is
        // a correction worth recording.
        operation.user_action = ACT.REJECTED;
      }
      renumber();
      renderPlan();
    })
  );

  body.querySelectorAll(".move-up").forEach((button) =>
    button.addEventListener("click", () => move(button.dataset.id, -1))
  );
  body.querySelectorAll(".move-down").forEach((button) =>
    button.addEventListener("click", () => move(button.dataset.id, 1))
  );
}

// ------------------------------------------------------------------ setups

function wireSetupRows() {
  const body = $("ops-body");

  body.querySelectorAll(".setup-name").forEach((input) =>
    input.addEventListener("input", () => {
      const setup = setupById(input.dataset.id);
      setup.name = input.value;
      if (setup.user_action === ACT.PENDING) setup.user_action = ACT.EDITED;
      renderSequence(activeOperations());
      refreshPlanImpact();
    })
  );

  body.querySelectorAll(".setup-time").forEach((input) =>
    input.addEventListener("input", () => {
      const setup = setupById(input.dataset.id);
      const raw = input.value.trim();
      // The system's estimate is never overwritten; the entry sits beside it.
      setup.user_setup_time_minutes = raw === "" ? null : Number(raw);
      if (setup.user_action === ACT.PENDING || setup.user_action === ACT.ACCEPTED) {
        setup.user_action =
          setup.user_setup_time_minutes === setup.system_setup_time_minutes
            ? ACT.ACCEPTED
            : ACT.EDITED;
      }
      input.classList.toggle("needs-input", setupTimeSource(setup) === TIME_SOURCE.NEEDS_INPUT);
      refreshUncostedNote();
      refreshPlanImpact();
    })
  );

  body.querySelectorAll(".setup-use-est").forEach((button) =>
    button.addEventListener("click", () => {
      const setup = setupById(button.dataset.id);
      setup.system_setup_time_accepted = true;
      if (setup.user_action === ACT.PENDING) setup.user_action = ACT.ACCEPTED;
      renderPlan();
    })
  );

  body.querySelectorAll(".setup-remove").forEach((button) =>
    button.addEventListener("click", () => {
      if (operationsInSetup(button.dataset.id).length) return;
      if (state.plan.setups.length <= 1) {
        showError("A plan needs at least one setup.");
        return;
      }
      state.plan.setups = state.plan.setups.filter((s) => s.setup_id !== button.dataset.id);
      renumberSetups();
      renderPlan();
    })
  );

  // Selecting a setup points at every feature it touches, so "what does this
  // fixturing actually reach?" has a visible answer on the model.
  body.querySelectorAll("tr.setup-row").forEach((row) =>
    row.addEventListener("click", (event) => {
      if (event.target.closest("button, select, input")) return;
      const members = operationsInSetup(row.dataset.setup);
      const ids = members.flatMap((operation) => operation.feature_ids || []);
      if (typeof selectFeatures === "function" && ids.length) {
        selectFeatures(ids, { label: setupById(row.dataset.setup).name });
      }
    })
  );

  body.querySelectorAll(".setup-up").forEach((button) =>
    button.addEventListener("click", () => moveSetup(button.dataset.id, -1))
  );
  body.querySelectorAll(".setup-down").forEach((button) =>
    button.addEventListener("click", () => moveSetup(button.dataset.id, 1))
  );

  body.querySelectorAll(".op-setup-choice").forEach((select) =>
    select.addEventListener("change", () => {
      const operation = operationById(select.dataset.id);
      const target = select.value;
      // Choosing the setup the system picked is not a correction any more.
      operation.user_setup_id = target === operation.system_setup_id ? null : target;
      if (operation.user_setup_id && operation.user_action === ACT.PENDING) {
        operation.user_action = ACT.EDITED;
      }
      renumber();
      renderPlan();
    })
  );
}

function renumberSetups() {
  setupsOf().forEach((setup, index) => {
    setup.sequence_position = index + 1;
  });
}

function moveSetup(setupId, offset) {
  const order = setupsOf();
  const index = order.findIndex((s) => s.setup_id === setupId);
  const target = index + offset;
  if (index < 0 || target < 0 || target >= order.length) return;
  order.splice(target, 0, order.splice(index, 1)[0]);
  order.forEach((setup, position) => {
    setup.sequence_position = position + 1;
  });
  renderPlan();
}

$("add-setup").addEventListener("click", () => {
  if (!state.plan) {
    state.plan = {
      setups: [], operations: [], units: "mm", source_filename: "", route_processes: decidedRouteProcesses(), as_formed_feature_types: decidedAsFormedTypes(),
    };
  }
  const used = new Set((state.plan.setups || []).map((s) => s.setup_id));
  let index = used.size + 1;
  while (used.has(`SETUP-${String(index).padStart(3, "0")}`)) index += 1;
  state.plan.setups.push({
    setup_id: `SETUP-${String(index).padStart(3, "0")}`,
    sequence_position: state.plan.setups.length + 1,
    name: `Setup ${state.plan.setups.length + 1}`,
    description: "",
    process_context: null,
    // Added by hand, so the system proposed nothing here — recording a grouping
    // it never made would put a false claim into the feedback data.
    origin: "user",
    system_operation_ids: [],
    system_grouping: "user_defined",
    system_grouping_reason: "Added by the engineer; the system proposed no such setup.",
    system_grouping_confidence: "low",
    system_grouping_assumptions: [],
    system_setup_time_minutes: null,
    system_setup_time_source: null,
    user_action: ACT.ADDED,
    user_setup_time_minutes: null,
    system_setup_time_accepted: false,
  });
  renumberSetups();
  renderPlan();
});

// ------------------------------------------------- setups by approach direction
//
// The server reads which way a tool must come from to reach each feature, checks
// it with straight rays and proposes one setup per direction
// (`/cad/setups/propose`). This section shows that proposal as sent and, when the
// engineer presses Apply, asks the server to apply it
// (`/cad/setups/apply-proposal`), which writes `user_setup_id`s through the
// plan's own regrouping. Nothing is grouped, counted or chosen here.

function approachRequestBody() {
  const payload = planPayload();
  if (!payload || !state.file) return null;
  const body = new FormData();
  body.append("file", state.file);
  body.append("manufacturing_plan", JSON.stringify(payload));
  // A component's plan is proposed on that component's own shape only.
  if (state.planComponentId) body.append("component_id", state.planComponentId);
  // The shop's longest boring-bar overhang is the engineer's; blank is sent as
  // nothing, and the server then reports each bar's reach without judging it.
  const ratio = $("approach-boring-ratio")?.value;
  if (ratio) body.append("boring_bar_overhang_ratio", ratio);
  // The machine is the engineer's choice; the default request is the 3-axis one.
  const machine = $("approach-machine")?.value || "3_axis_mill";
  if (machine !== "3_axis_mill") {
    body.append("machine", machine);
    const axis = $("approach-rotary-axis")?.value;
    if (axis) body.append("rotary_axis", axis);
  }
  return body;
}

function wireApproachMachine() {
  const machine = $("approach-machine");
  const axis = $("approach-rotary-axis");
  if (!machine || !axis || machine.dataset.wired) return;
  machine.dataset.wired = "1";
  // A browser may restore the select's value on reload; the axis follows it.
  axis.disabled = machine.value !== "4_axis_indexer";
  machine.addEventListener("change", () => {
    axis.disabled = machine.value !== "4_axis_indexer";
    // A proposal was for the machine that is no longer chosen.
    state.approachProposal = null;
    renderApproachProposal();
  });
  axis.addEventListener("change", () => {
    state.approachProposal = null;
    renderApproachProposal();
  });
  $("approach-boring-ratio")?.addEventListener("change", () => {
    // A proposal judged against another overhang limit no longer applies.
    state.approachProposal = null;
    renderApproachProposal();
  });
}

async function proposeSetups() {
  const body = approachRequestBody();
  if (!body) {
    showError("Build a manufacturing plan from a CAD file first.");
    return;
  }
  $("approach-proposal").innerHTML = `<p class="hint">Casting rays against the CAD…</p>`;
  try {
    state.approachProposal = await api("/cad/setups/propose", { method: "POST", body });
    state.approachProposalPlan = JSON.stringify(planPayload());
    state.approachApplied = null;
  } catch (error) {
    $("approach-proposal").innerHTML = "";
    showError(error.message);
    return;
  }
  renderApproachProposal();
}

function approachSetupItem(setup) {
  const operations = setup.operations
    .map(
      (placed) =>
        `<li><span class="mono">${escapeHtml(placed.operation_id)}</span>
          ${escapeHtml(placed.operation_name)}
          <span class="muted">— ${escapeHtml(placed.feature_ids.join(", "))},
          ${placed.access === "flank" ? "cut by the tool's flank" : placed.access === "lathe" ? "turned" : "head-on"}${
            placed.index_positions && placed.index_positions.length
              ? ` at ${escapeHtml(placed.index_positions.join(", "))}`
              : ""
          }</span></li>`
    )
    .join("");
  // The index line applying adds: the server's time and reason, shown as sent.
  const index = setup.index_time;
  const indexLine = index
    ? `<li><em>Index line, added on apply</em> — ${setup.index_moves_per_part} move(s) per part:
         ${
           index.time_status === "estimated"
             ? `<strong>${escapeHtml(String(index.cycle_time_minutes))} min per part</strong>,
                charged per part, uncommitted until you accept it`
             : `<strong>needs a time</strong> — ${escapeHtml(index.reason)}`
         }</li>`
    : "";
  return `<li class="approach-setup" data-position="${setup.position}">
      <strong>Setup ${setup.position} — ${escapeHtml(setup.direction_label)}</strong>
      <span class="muted">· ${setup.operation_ids.length} operation(s)${
        setup.index_positions.length ? ` at ${setup.index_positions.length} index position(s)` : ""
      }</span>
      <button type="button" class="secondary tiny approach-show" data-position="${setup.position}">Show on model</button>
      <ul class="declined-list">${operations}${indexLine}</ul>
    </li>`;
}

function renderApproachProposal() {
  wireApproachMachine();
  const box = $("approach-proposal");
  const apply = $("apply-approach");
  const proposal = state.approachProposal;
  if (!box || !apply) return;
  if (!proposal) {
    box.innerHTML = state.approachApplied
      ? `<p class="hint">${escapeHtml(state.approachApplied)}</p>`
      : "";
    apply.classList.add("hidden");
    return;
  }
  if (!proposal.available) {
    box.innerHTML = `<p class="warning-inline">No proposal: ${escapeHtml(proposal.unavailable_reason || "")}</p>`;
    apply.classList.add("hidden");
    return;
  }

  const stale = state.approachProposalPlan !== JSON.stringify(planPayload());
  const unplaced = proposal.unplaced
    .map(
      (entry) =>
        `<li><span class="mono">${escapeHtml(entry.operation_id)}</span>
          ${escapeHtml(entry.operation_name)} — <strong>${escapeHtml(entry.status.replace(/_/g, " "))}</strong>:
          ${escapeHtml(entry.reason)}</li>`
    )
    .join("");
  box.innerHTML =
    `<p class="hint"><strong>${proposal.setups.length} setup(s) proposed</strong> for
      ${proposal.considered_operation_count} milled, drilled or turned operation(s) ·
      confidence <strong>${escapeHtml(proposal.confidence)}</strong> —
      ${escapeHtml(proposal.confidence_reason)}</p>` +
    (proposal.rotary_axis
      ? `<p class="hint">Rotary axis <strong>${escapeHtml(proposal.rotary_axis)}</strong> —
          ${escapeHtml(proposal.rotary_axis_basis || "")}</p>`
      : "") +
    (stale
      ? `<p class="warning-inline">The plan has changed since this proposal. Applying recomputes it
          from the plan as it is now.</p>`
      : "") +
    `<ol class="feature-summary">${proposal.setups.map(approachSetupItem).join("")}</ol>` +
    (unplaced
      ? `<p class="hint"><strong>Not placed</strong> — left in the setup they are in now:</p>
         <ul class="declined-list">${unplaced}</ul>`
      : "") +
    `<details class="detail-toggle"><summary>What this does not check</summary>
       <ul class="declined-list">
         ${proposal.limitations.map((line) => `<li>${escapeHtml(line)}</li>`).join("")}
         <li>${escapeHtml(proposal.machine_note)}</li>
         <li>${escapeHtml(proposal.algorithm_note)}</li>
       </ul></details>` +
    `<p class="hint">${escapeHtml(proposal.note)}</p>`;
  apply.classList.toggle("hidden", proposal.setups.length === 0);

  box.querySelectorAll("button.approach-show").forEach((button) =>
    button.addEventListener("click", () => showApproachSetup(Number(button.dataset.position)))
  );
}

// Points at the setup's features with the existing feature selection, then draws
// the approach direction as a line at one of the setup's own ray origins. Both
// the point and the direction are the server's.
function showApproachSetup(position) {
  const proposal = state.approachProposal;
  const setup = proposal && proposal.setups.find((entry) => entry.position === position);
  if (!setup) return;
  if (typeof selectFeatures === "function") {
    selectFeatures(setup.feature_ids, { label: `Setup ${setup.position} — ${setup.direction_label}` });
  }
  if (window.CadViewer && setup.marker_origin) {
    window.CadViewer.markFeature?.(
      { location: setup.marker_origin, axis: setup.direction },
      { keep: true }
    );
  }
}

async function applyApproachProposal() {
  const body = approachRequestBody();
  if (!body) return;
  let applied;
  try {
    applied = await api("/cad/setups/apply-proposal", { method: "POST", body });
  } catch (error) {
    showError(error.message);
    return;
  }
  // The server's plan replaces the table's, keeping only the browser's
  // display-only `_` fields, and in place, so a component's plan entry that
  // `state.plan` points at is updated with it.
  const previous = new Map(state.plan.operations.map((operation) => [operation.operation_id, operation]));
  state.plan.setups = applied.plan.setups;
  state.plan.operations = applied.plan.operations.map((operation) => {
    const before = previous.get(operation.operation_id) || {};
    const display = {};
    Object.keys(before)
      .filter((key) => key.startsWith("_"))
      .forEach((key) => {
        display[key] = before[key];
      });
    return { ...operation, ...display };
  });
  state.approachProposal = null;
  state.approachApplied =
    `Applied: ${applied.created_setup_ids.length} setup(s) created, ` +
    `${applied.moved_operation_ids.length} operation(s) moved` +
    (applied.removed_setup_ids.length ? `, ${applied.removed_setup_ids.join(", ")} left empty and removed` : "") +
    (applied.left_in_place.length ? `, ${applied.left_in_place.length} left where they were` : "") +
    // An index line goes with its setup's work: the server says which it removed
    // and which it kept with their accepted time cleared.
    (applied.removed_operation_ids && applied.removed_operation_ids.length
      ? `, earlier index line(s) ${applied.removed_operation_ids.join(", ")} removed with the work they indexed`
      : "") +
    (applied.stale_index_line_ids && applied.stale_index_line_ids.length
      ? `; index line(s) ${applied.stale_index_line_ids.join(", ")} kept for the work still in their setup, ` +
        "but their time is no longer accepted — check the moves and accept again or type a time"
      : "") +
    `. ${applied.note}`;
  renderPlan();
}

$("propose-setups").addEventListener("click", proposeSetups);
$("apply-approach").addEventListener("click", applyApproachProposal);

// ---------------------------------------------------------- the cost impact
//
// The browser does no costing arithmetic: it sends the plan to the backend,
// which prices it through the same unmodified calculators an estimate uses. So
// the preview and the estimate cannot disagree, and moving an operation between
// setups shows its real effect before anyone commits to it.

let lastImpact = null;
let impactPending = null;

function refreshPlanImpact() {
  const payload = planPayload();
  const box = $("plan-impact");
  if (!payload || !payload.operations.length) {
    box.classList.add("hidden");
    return;
  }
  clearTimeout(impactPending);
  impactPending = setTimeout(async () => {
    const params = new URLSearchParams({ quantity: String(Number($("quantity").value) || 1) });
    if ($("rate_set_id").value) params.set("rate_set_id", $("rate_set_id").value);
    if ($("rate_set_version").value) params.set("rate_set_version", $("rate_set_version").value);
    let preview;
    try {
      preview = await api(`/operations/plan-cost-preview?${params}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
    } catch (error) {
      box.classList.add("hidden");
      return;
    }
    renderPlanImpact(preview);
  }, 250);
}

function renderPlanImpact(preview) {
  const box = $("plan-impact");
  const time = preview.time;
  const delta = lastImpact
    ? {
        setup: round2(time.total_setup_time_minutes - lastImpact.time.total_setup_time_minutes),
        cycle: round2(time.total_cycle_time_minutes - lastImpact.time.total_cycle_time_minutes),
        cost: round2(preview.total_operation_cost - lastImpact.total_operation_cost),
        setups: time.setup_count - lastImpact.time.setup_count,
      }
    : null;

  const signed = (value, unit) => `${value > 0 ? "+" : ""}${number(value, 2)}${unit}`;

  const changes = [];
  if (delta && delta.setups) changes.push(signed(delta.setups, " setup"));
  if (delta && delta.setup) changes.push(signed(delta.setup, " min setup time"));
  if (delta && delta.cycle) changes.push(signed(delta.cycle, " min cycle time"));
  if (delta && delta.cost) changes.push(`${signed(delta.cost, "")} ${escapeHtml(preview.currency)}`);

  box.innerHTML =
    `<div class="impact-figures">
       <span><strong>${time.setup_count}</strong> setup${time.setup_count === 1 ? "" : "s"}</span>
       <span>Setup time <strong>${number(time.total_setup_time_minutes, 2)} min</strong>
         <span class="muted">(charged once each)</span></span>
       <span>Cycle time <strong>${number(time.total_cycle_time_minutes, 2)} min</strong>
         <span class="muted">(over ${time.quantity} part(s))</span></span>
       <span>Operation cost <strong>${money(preview.total_operation_cost, preview.currency)}</strong>
         <span class="muted">= ${money(preview.setup_cost, preview.currency)} setup +
         ${money(preview.run_cost, preview.currency)} run</span></span>
     </div>` +
    (changes.length
      ? `<div class="impact-delta">Since your last change: ${changes.join(" · ")}</div>`
      : "") +
    (time.setups_needing_time.length
      ? `<div class="impact-warning">${time.setups_needing_time.length} setup(s) have no committed
         setup time, so no setup cost is charged for them. Nothing is assumed.</div>`
      : "") +
    (preview.unpriced_processes.length
      ? `<div class="impact-warning">This rate set prices no
         ${escapeHtml(preview.unpriced_processes.join(", "))}, so those operations are not costed.</div>`
      : "");
  box.classList.remove("hidden");
  lastImpact = preview;
}

function round2(value) {
  return Math.round(value * 100) / 100;
}

// Reordering never crosses a setup boundary: moving work to another fixturing is
// a different decision with a different cost, and has its own control.
function move(operationId, offset) {
  const operation = operationById(operationId);
  const order = operationsInSetup(setupOf(operation));
  const index = order.findIndex((o) => o.operation_id === operationId);
  const target = index + offset;
  if (index < 0 || target < 0 || target >= order.length) return;
  order.splice(target, 0, order.splice(index, 1)[0]);
  order.forEach((o, position) => {
    o.sequence_position = position + 1;
  });
  renderPlan();
}

$("use-all-estimates").addEventListener("click", () => {
  activeOperations().forEach((operation) => {
    if (systemTimeApplies(operation)) {
      operation.system_time_accepted = true;
      if (operation.user_action === ACT.PENDING) operation.user_action = ACT.ACCEPTED;
    }
  });
  renderPlan();
});

$("add-op").addEventListener("click", () => {
  if (!state.plan) {
    state.plan = {
      setups: [], operations: [], units: "mm", source_filename: "", route_processes: decidedRouteProcesses(), as_formed_feature_types: decidedAsFormedTypes(),
    };
  }
  manualCounter += 1;
  if (!state.plan.setups || !state.plan.setups.length) $("add-setup").click();
  // A line added under a chosen route starts as one of the route's own
  // processes, so it lands in the route's stage rather than outside it.
  const processes = [
    ...(routeProcesses() || []),
    ...Object.keys((state.rateSet && state.rateSet.operations) || {}),
  ];
  const target = setupsOf()[setupsOf().length - 1];
  state.plan.operations.push({
    operation_id: `OP-USER-${manualCounter}`,
    sequence_position: operationsInSetup(target.setup_id).length + 1,
    system_setup_id: target.setup_id,
    user_setup_id: null,
    feature_ids: [],
    feature_label: "",
    operation_name: `Operation ${manualCounter}`,
    origin: "user",
    user_action: ACT.ADDED,
    system_suggested_operation: null,
    system_suggestion_confidence: null,
    system_suggestion_rule: null,
    system_time_status: "needs_user_input",
    system_time_reason: "Added by the engineer; the system proposed nothing for this line.",
    system_time_evidence: [],
    system_time_assumptions: [],
    system_time_missing: [],
    user_operation_type: processes[0] || "milling",
    user_setup_time: null,
    user_cycle_time: null,
    system_time_accepted: false,
    source_faces: [],
    source_facets: [],
    dimensions: {},
  });
  renumber();
  renderPlan();
});

// The visible half of the rule the backend enforces: a row with no committed
// cycle time is not costed, and is said so rather than quietly dropped.
function refreshUncostedNote() {
  const uncosted = activeOperations().filter((operation) => !isCostable(operation));
  const note = $("ops-uncosted");
  setTimeout(notifyPlanChanged, 0);
  if (!uncosted.length) {
    note.classList.add("hidden");
    note.textContent = "";
    return;
  }
  note.textContent =
    `${uncosted.length} operation${uncosted.length === 1 ? "" : "s"} ` +
    `${uncosted.length === 1 ? "has" : "have"} no committed time, so ` +
    `${uncosted.length === 1 ? "it is" : "they are"} not costed. ` +
    "Accept the estimate or enter a cycle time to include " +
    `${uncosted.length === 1 ? "it" : "them"}. Nothing is assumed.`;
  // Two reasons a row can look timed and still not be: say each in words.
  const tooSmall = uncosted.filter(
    (operation) => estimateBelowResolution(operation) || systemTimeIsZero(operation)
  );
  if (tooSmall.length) {
    note.textContent +=
      ` ${tooSmall.length} of these ${tooSmall.length === 1 ? "has" : "have"} an estimated ` +
      "cycle below what an estimate is reported to, so no estimate is offered: enter a cycle " +
      "time. No minimum is assumed.";
  }
  if (uncosted.some((operation) => operation._zeroCycleTyped)) {
    note.textContent += ` ${ZERO_CYCLE_TIME_NOTE}`;
  }
  note.classList.remove("hidden");
}

// Whatever the plan now says about committed time, the overview says the same:
// this is the one count, read through `isCostable`, never a second opinion.
function notifyPlanChanged() {
  if (typeof refreshFlowChrome === "function") refreshFlowChrome();
}

/**
 * The plan as the backend's `ManufacturingPlan` expects it. The private `_`
 * fields used only for the UI's explanation row are stripped.
 */
function planPayload() {
  if (!state.plan || !state.plan.operations.length) return null;
  return {
    setups: state.plan.setups || [],
    units: state.plan.units || "mm",
    source_filename: state.plan.source_filename || "",
    // Copied explicitly: this builder is a persistence path, and a field it
    // does not copy never reaches the server.
    route_processes: routeProcesses(),
    as_formed_feature_types: asFormedTypes(),
    time_profile_id: state.plan.time_profile_id || null,
    time_profile_version: state.plan.time_profile_version || null,
    time_profile_name: state.plan.time_profile_name || null,
    operations: state.plan.operations.map((operation) => {
      const copy = { ...operation };
      Object.keys(copy)
        .filter((key) => key.startsWith("_"))
        .forEach((key) => delete copy[key]);
      return copy;
    }),
  };
}
