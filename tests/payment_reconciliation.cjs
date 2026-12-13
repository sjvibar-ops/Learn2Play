const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");
const {runInNewContext} = require("node:vm");
const source = readFileSync(join(__dirname, "../Frontend/static/js/payments.js"), "utf8");

function form(dataset, elements) {
  const button = {disabled:false};
  return {dataset, elements, button, listeners:{},
    addEventListener(name, callback) {this.listeners[name] = callback;},
    querySelectorAll() {return [button];}};
}

async function exercise({ending=false, failure=false, state="REFUNDED"}={}) {
  const elements = {};
  for (const name of ["state","reason","student_explanation","confirmation_notes","evidence_reference","authority_name","authority_capacity"]) {
    elements[name] = {value: name === "state" ? state : `DEMO ${name}`};
  }
  for (const name of ["independent_check_confirmed","funds_received_confirmed","authorized_refund_confirmed","account_holder_refund_confirmed","authorized_retention_confirmed"]) {
    elements[name] = {checked:name === "account_holder_refund_confirmed"};
  }
  const reconciliation = form({id:"9",version:"2"}, elements);
  const booking = form({bookingId:"7"}, {reason:{value:"DEMO booking ending reason"}});
  const feedback = {textContent:""};
  const requests = [];
  let reloads = 0;
  runInNewContext(source, {
    document: {
      getElementById: id => id === "paymentFeedback" ? feedback : null,
      querySelector: () => ({content:"DEMO-CSRF-TOKEN"}),
      querySelectorAll: selector => selector === ".payment-reconciliation-form" ? [reconciliation] : selector === ".admin-booking-end" ? [booking] : [],
    },
    window: {location:{reload(){reloads++;}}},
    fetch: async (url, options) => {
      requests.push({url,options});
      return {ok:!failure,json:async()=> failure ? {ok:false,message:"External confirmation is required."} : {ok:true}};
    },
  });
  const selected = ending ? booking : reconciliation;
  selected.listeners.submit({preventDefault(){},submitter:{value:"cancel"}});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(requests.length,1);
  assert.equal(requests[0].options.method,"POST");
  assert.equal(requests[0].options.credentials,"same-origin");
  assert.equal(requests[0].options.headers["X-CSRFToken"],"DEMO-CSRF-TOKEN");
  assert.equal(requests[0].options.headers["Content-Type"],"application/json");
  if (ending) {
    assert.equal(requests[0].url,"/api/admin/bookings/7/cancel");
    assert.deepEqual(JSON.parse(requests[0].options.body),{reason:"DEMO booking ending reason"});
  } else {
    assert.equal(requests[0].url,"/api/admin/payments/9/reconcile");
    const body = JSON.parse(requests[0].options.body);
    assert.equal(body.expected_version,2);
    assert.equal(body.state,state);
    assert.equal(body.account_holder_refund_confirmed,true);
    assert.equal(body.authorized_retention_confirmed,false);
    assert.equal(body.student_explanation,"DEMO student_explanation");
    assert.equal(body.confirmation_notes,"DEMO confirmation_notes");
    assert.equal(body.authority_name,"DEMO authority_name");
  }
  assert.equal(reloads,failure ? 0 : 1);
  if (failure) {
    assert.equal(feedback.textContent,"External confirmation is required.");
    assert.equal(selected.button.disabled,false);
  }
}

async function learnerSessionsUsePublicRefundStatus() {
  const states = [
    ["REFUND_PENDING", "Your refund is awaiting external recording or confirmation."],
    ["REFUND_REVIEW", "Your refund requires manual financial review."],
    ["PARTIALLY_REFUNDED", "A partial external refund was confirmed."],
    ["REFUNDED", "The full external refund was confirmed."],
  ];
  const bookings = states.map(([state, explanation], i) => ({
    id: i + 1, student_id: 1, provider_id: 2, status: i < 2 ? "cancelled" : "completed",
    start_time: "2025-01-01T12:00:00Z", duration: 60, payment_status: "VERIFIED",
    payment_satisfied: true, reconciliation_state: state, reconciliation_explanation: explanation,
  }));
  const list = {innerHTML: "", querySelectorAll: () => []};
  runInNewContext(readFileSync(join(__dirname, "../Frontend/static/js/sessions.js"), "utf8"), {
    document: {
      getElementById: id => id === "sessionList" ? list : null,
      querySelector: () => null,
      querySelectorAll: () => [],
      addEventListener() {},
    },
    window: {L2UserId: 1, setInterval() {}},
    console,
    fetch: async url => ({ok: true, json: async () => url === "/api/bookings" ? {ok: true, bookings} : {}}),
  });
  await new Promise(resolve => setImmediate(resolve));
  for (const [, explanation] of states) assert.ok(list.innerHTML.includes(explanation), explanation);
  assert.ok(!list.innerHTML.includes("Booking-end reconciliation:"));
}

async function staleAdminReviewShowsConflict(action) {
  const review = form({id: "9", revision: "2"}, {reason: {value: "Reviewed receipt"}, confirmed: {checked: true}});
  const feedback = {textContent: ""};
  const requests = [];
  let reloads = 0;
  const message = "The receipt revision changed. Reload and review the current proof.";
  runInNewContext(source, {
    document: {
      getElementById: id => id === "paymentFeedback" ? feedback : null,
      querySelector: () => ({content: "DEMO-CSRF-TOKEN"}),
      querySelectorAll: selector => selector === ".payment-review" ? [review] : [],
    },
    window: {location: {reload() { reloads++; }}},
    fetch: async (url, options) => {
      requests.push({url, options});
      return {ok: false, status: 409, json: async () => ({ok: false, message})};
    },
  });
  review.listeners.submit({preventDefault() {}, submitter: {value: action}});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(requests.length, 1);
  assert.equal(requests[0].url, `/api/admin/payments/9/${action}`);
  assert.equal(JSON.parse(requests[0].options.body).expected_revision, 2);
  assert.equal(requests[0].options.headers["X-CSRFToken"], "DEMO-CSRF-TOKEN");
  assert.equal(feedback.textContent, message);
  assert.equal(reloads, 0);
}

function exerciseQrDisplay() {
  for (const complete of [false, true]) {
    for (const loaded of [false, true]) {
      const listeners = {};
      const retryListeners = {};
      const elements = {
        paymentQrStage: { dataset: { qrState: "loading" } },
        paymentQrLoading: { hidden: false },
        paymentQr: {
          complete,
          naturalWidth: complete && loaded ? 268 : 0,
          src: "/payments/bookings/1/qr",
          dataset: { qrSrc: "/payments/bookings/1/qr" },
          addEventListener(name, callback) { listeners[name] = callback; },
        },
        paymentQrImage: { hidden: true },
        paymentQrInstructions: { hidden: true },
        paymentQrUnavailable: { hidden: true },
        paymentQrRetry: {
          disabled: false,
          addEventListener(name, callback) { retryListeners[name] = callback; },
        },
      };
      runInNewContext(source, {
        document: {
          getElementById: id => elements[id] ?? null,
          querySelectorAll: () => [],
        },
      });
      if (!complete) {
        // Slow loading state: loading indicator visible, image/instructions/error all hidden.
        assert.equal(elements.paymentQrStage.dataset.qrState, "loading");
        assert.equal(elements.paymentQrLoading.hidden, false);
        assert.equal(elements.paymentQrImage.hidden, true);
        assert.equal(elements.paymentQrInstructions.hidden, true);
        assert.equal(elements.paymentQrUnavailable.hidden, true);
        assert.equal(elements.paymentQrRetry.disabled, true);
        elements.paymentQr.naturalWidth = loaded ? 268 : 0;
        listeners[loaded ? "load" : "error"]();
      }
      assert.equal(elements.paymentQrStage.dataset.qrState, loaded ? "loaded" : "error");
      assert.equal(elements.paymentQrLoading.hidden, true);
      assert.equal(elements.paymentQrImage.hidden, !loaded);
      assert.equal(elements.paymentQrInstructions.hidden, !loaded);
      assert.equal(elements.paymentQrUnavailable.hidden, loaded);
      assert.equal(elements.paymentQrRetry.disabled, false);

      if (!loaded) {
        // Retry flow: clicking Retry returns to loading state with a cache-busting src and recovers on load.
        retryListeners.click();
        assert.equal(elements.paymentQrStage.dataset.qrState, "loading");
        assert.equal(elements.paymentQrLoading.hidden, false);
        assert.equal(elements.paymentQrImage.hidden, true);
        assert.equal(elements.paymentQrInstructions.hidden, true);
        assert.equal(elements.paymentQrUnavailable.hidden, true);
        assert.equal(elements.paymentQrRetry.disabled, true);
        assert.match(elements.paymentQr.src, /^\/payments\/bookings\/1\/qr\?_retry=\d+$/);

        elements.paymentQr.naturalWidth = 268;
        listeners.load();
        assert.equal(elements.paymentQrStage.dataset.qrState, "loaded");
        assert.equal(elements.paymentQrLoading.hidden, true);
        assert.equal(elements.paymentQrImage.hidden, false);
        assert.equal(elements.paymentQrInstructions.hidden, false);
        assert.equal(elements.paymentQrUnavailable.hidden, true);
      }
    }
  }
}

(async()=>{
  exerciseQrDisplay();
  await exercise();
  await exercise({failure:true});
  await exercise({ending:true});
  await learnerSessionsUsePublicRefundStatus();
  await staleAdminReviewShowsConflict("approve");
  await staleAdminReviewShowsConflict("reject");
})().catch(error=>{console.error(error);process.exitCode=1;});
