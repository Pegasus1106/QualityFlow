// Optional k6 variant of the ingestion workload:
//   docker run --rm --network qualityflow_default -e QF_API_URL=http://api:8000 -v $PWD:/s grafana/k6 run /s/tests/performance/ingest.k6.js
import http from "k6/http";
import { check } from "k6";
import { uuidv4 } from "https://jslib.k6.io/k6-utils/1.4.0/index.js";

const BASE = __ENV.QF_API_URL || "http://127.0.0.1:8000";
export const options = {
  scenarios: { ingest: { executor: "constant-arrival-rate", rate: Number(__ENV.RATE || 10), timeUnit: "1s",
                         duration: __ENV.DURATION || "5m", preAllocatedVUs: 20, maxVUs: 50 } },
  thresholds: { "http_req_duration{name:events}": ["p(95)<250"] },
};
export function setup() {
  const r = http.post(`${BASE}/api/v1/sessions`, JSON.stringify({ username: "engineer", password: __ENV.QF_DEMO_PASSWORD || "demo-password" }),
    { headers: { "Content-Type": "application/json" } });
  return { token: r.json("token") };
}
export default function (data) {
  const i = Math.floor(Math.random() * 10000);
  const ev = { schema_version: 1, event_id: uuidv4(), device_id: `sim-device-${String(i % 50).padStart(4, "0")}`,
    observed_at: new Date().toISOString().replace(/\.\d+Z$/, "Z"),
    features: { type: "LMH"[i % 3], air_temperature_k: 298.1, process_temperature_k: 308.6, rotational_speed_rpm: 1500,
                torque_nm: 30 + (i % 40), tool_wear_min: i % 240 } };
  const r = http.post(`${BASE}/api/v1/events`, JSON.stringify(ev), { headers: { "Content-Type": "application/json",
    Authorization: `Bearer ${data.token}` }, tags: { name: "events" } });
  check(r, { "202 accepted": (x) => x.status === 202 });
}
