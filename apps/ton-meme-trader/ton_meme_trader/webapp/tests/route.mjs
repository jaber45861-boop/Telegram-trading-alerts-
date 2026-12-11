import { normalizeRouteHash } from "../src/lib/route.js";

const cases = [
  ["", "#/"],
  ["#", "#/"],
  ["#/", "#/"],
  ["#tgWebAppData=query_id%3D123&tgWebAppVersion=7.0&tgWebAppPlatform=android", "#/"],
  ["#?tgWebAppStartParam=foo", "#/"],
  ["#/explore", "#/explore"],
];

for (const [input, expected] of cases) {
  const out = normalizeRouteHash(input);
  if (out !== expected.replace(/^#/, "") && `#${out}` !== expected) {
    console.error("FAIL", JSON.stringify(input), "->", JSON.stringify(out), "expected", expected);
    process.exit(1);
  }
}
console.log("route tests: OK");