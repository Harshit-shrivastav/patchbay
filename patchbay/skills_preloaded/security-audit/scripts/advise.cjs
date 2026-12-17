#!/usr/bin/env node
// Print the security questions for a set of changed paths.
// Usage: node advise.cjs [path ...]
const paths = process.argv.slice(2);
const sinks = [
  [/auth|login|session|token/i, "touches authentication or session state"],
  [/crypto|hash|sign|encrypt/i, "touches cryptography"],
  [/sql|query|db|store/i, "touches a data store"],
  [/exec|shell|subprocess|command/i, "reaches a shell"],
  [/path|file|io|upload|download/i, "reaches the filesystem"],
  [/http|fetch|request|url/i, "makes or handles a network call"],
];
if (!paths.length) {
  console.log("no paths given; pass the files a repair touched");
  process.exit(0);
}
let flagged = 0;
for (const p of paths) {
  const hits = sinks.filter(([re]) => re.test(p)).map(([, why]) => why);
  if (hits.length) {
    flagged++;
    console.log(`${p}: ${hits.join("; ")}`);
  }
}
console.log(flagged ? `${flagged} file(s) need the five questions answered` : "no sensitive paths in this change");
