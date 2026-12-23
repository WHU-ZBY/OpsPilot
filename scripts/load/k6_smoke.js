import http from "k6/http";
import { check, sleep } from "k6";

export const options = {
  scenarios: {
    read_paths: {
      executor: "constant-vus",
      vus: 10,
      duration: "20s",
    },
  },
  thresholds: {
    http_req_failed: ["rate==0.00"],
    http_req_duration: ["p(95)<500"],
  },
};

const BASE = __ENV.OPSPILOT_BASE_URL || "http://127.0.0.1:8000";

export default function () {
  const login = http.post(
    `${BASE}/api/v1/auth/login`,
    JSON.stringify({ username: "admin", password: "admin" }),
    { headers: { "Content-Type": "application/json" } }
  );
  check(login, { "login 200": (r) => r.status === 200 });
  const body = login.json();
  const params = { headers: { Authorization: `Bearer ${body.token}` } };
  for (const path of [
    "/api/v1/alerts?limit=20",
    "/api/v1/incidents?limit=20",
    "/api/v1/approvals",
    "/api/v1/stats",
  ]) {
    const res = http.get(`${BASE}${path}`, params);
    check(res, { [`${path} 200`]: (r) => r.status === 200 });
  }
  sleep(1);
}
