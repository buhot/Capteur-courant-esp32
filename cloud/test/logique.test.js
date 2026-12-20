import { test } from "node:test";
import assert from "node:assert/strict";
import {
  Tarif, local, minuitLocal, traiterMessage, lireCles, boitierAutorise, verifierJetonAccess, verifierDate,
} from "../src/logique.js";

const P = "Europe/Paris";

test("heure locale et minuit, été comme hiver", () => {
  assert.equal(local(Date.UTC(2026, 11, 20, 23, 30) / 1000, P).date, "2026-12-21");
  assert.equal(minuitLocal("2026-12-21", P), Date.UTC(2026, 11, 20, 23) / 1000);
  assert.equal(minuitLocal("2026-07-14", P), Date.UTC(2026, 6, 13, 22) / 1000);
  // jour du passage à l'heure d'été : 23 h
  assert.equal(minuitLocal("2027-03-29", P) - minuitLocal("2027-03-28", P), 23 * 3600);
});

test("heures creuses 22:30-06:30, à cheval sur minuit", () => {
  const t = new Tarif(P, ["22:30-06:30"]);
  const ts = (h, m) => Date.UTC(2026, 11, 20, h - 1, m) / 1000;   // hiver : UTC+1
  assert.equal(t.estCreuse(ts(22, 29)), false);
  assert.equal(t.estCreuse(ts(22, 30)), true);
  assert.equal(t.estCreuse(ts(3, 0)), true);
  assert.equal(t.estCreuse(ts(6, 30)), false);
  assert.equal(t.estCreuse(ts(12, 0)), false);
});

test("énergie : premier message, suite, redémarrage, recul", () => {
  const msg = (boot, wh) => ({ id: "a", boot, v: 230, voies: [{ n: 1, nom: "PAC", i: 1, p: 230, wh }] });
  let r = traiterMessage(msg(7, 10), null, 120);
  assert.equal(r.minutes[0].wh, 0);                       // pas de référence : rien inventé
  r = traiterMessage(msg(7, 12.5), { boot: 7, wh: r.wh }, 150);
  assert.equal(r.minutes[0].wh, 2.5);
  assert.equal(r.minutes[0].ts, 120);
  r = traiterMessage(msg(8, 0.4), { boot: 7, wh: { 1: 12.5 } }, 180);
  assert.equal(r.minutes[0].wh, 0.4);                     // l'ESP32 a redémarré
  r = traiterMessage(msg(8, 0.1), { boot: 8, wh: { 1: 0.4 } }, 200);
  assert.equal(r.minutes[0].wh, 0);                       // cumul qui recule : 0
  assert.equal(r.noms[1], "PAC");
});

test("message illisible refusé", () => {
  assert.throws(() => traiterMessage({ boot: 1 }, null, 0));
  assert.throws(() => traiterMessage({ voies: [] }, null, 0));
  assert.throws(() => verifierDate("2026-02-30"));
});

test("clés des boîtiers", async () => {
  const cles = lireCles("proto1:0123456789abcdef0123, ami1:fedcba9876543210fedc, court:123");
  assert.equal(cles.size, 2);                             // clé trop courte ignorée
  assert.equal(await boitierAutorise("Bearer fedcba9876543210fedc", cles), "ami1");
  assert.equal(await boitierAutorise("Bearer mauvaise-cle-0000000000", cles), null);
  assert.equal(await boitierAutorise(null, cles), null);
});

test("jeton Access : signature, audience, émetteur, expiration", async () => {
  const paire = await crypto.subtle.generateKey(
    { name: "RSASSA-PKCS1-v1_5", modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: "SHA-256" },
    true, ["sign", "verify"]);
  const jwk = { ...(await crypto.subtle.exportKey("jwk", paire.publicKey)), kid: "k1" };
  const b64 = (o) => Buffer.from(typeof o === "string" ? o : JSON.stringify(o)).toString("base64url");
  const signer = async (contenu) => {
    const corps = `${b64({ alg: "RS256", kid: "k1" })}.${b64(contenu)}`;
    const sig = await crypto.subtle.sign("RSASSA-PKCS1-v1_5", paire.privateKey, new TextEncoder().encode(corps));
    return `${corps}.${Buffer.from(sig).toString("base64url")}`;
  };
  const attendu = { equipe: "eq", aud: "AUD1", maintenant: 1000 };
  const bon = { aud: ["AUD1"], iss: "https://eq.cloudflareaccess.com", exp: 2000, email: "x@y" };
  assert.equal((await verifierJetonAccess(await signer(bon), { keys: [jwk] }, attendu)).email, "x@y");
  await assert.rejects(verifierJetonAccess(await signer({ ...bon, aud: ["AUTRE"] }), { keys: [jwk] }, attendu));
  await assert.rejects(verifierJetonAccess(await signer({ ...bon, iss: "https://x.cloudflareaccess.com" }), { keys: [jwk] }, attendu));
  await assert.rejects(verifierJetonAccess(await signer({ ...bon, exp: 999 }), { keys: [jwk] }, attendu));
  const falsifie = (await signer(bon)).replace(/\.[^.]+\./, `.${b64({ ...bon, email: "pirate" })}.`);
  await assert.rejects(verifierJetonAccess(falsifie, { keys: [jwk] }, attendu));
});
