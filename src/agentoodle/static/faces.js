// Faces for the agents: friendly round heads of people who do not exist, put together from parts with Three.js (static/three, MIT). What is kept for an agent is the choice of its parts; the same parts always make the same picture.
import * as T from '/static/three/three.module.js';

export const PARTS = {
  skin: ['#ffe0cb', '#f8cdaf', '#eeb78f', '#dd9f74', '#c48455', '#a1663d', '#7c4a2b', '#5d3620'],
  colour: ['#17130f', '#2c1c13', '#4b2c1a', '#75431f', '#a5602a', '#c8883e', '#e2b865', '#8c2f1c', '#8f8f96', '#dcdce0'],
  hair: ['short', 'side', 'quiff', 'curls', 'afro', 'crop', 'bald', 'long', 'waves', 'bob', 'bun', 'tail', 'ringlets'],
  eyes: ['#4a2c17', '#2b1a10', '#6b4a22', '#3f6b46', '#3f72a8', '#6c7f8d'],
  beard: ['none', 'stubble', 'short', 'full', 'moustache', 'goatee'],
  glasses: ['none', 'round', 'square'], hat: ['none', 'cap', 'beanie'], headset: [false, true], lashes: [false, true],
  top: ['#5b6cf0', '#e0685f', '#2f9c8a', '#f0a63c', '#8a58d6', '#3a4460', '#e48bb0', '#7fb069', '#f2f2f5'],
  ground: ['#dcd3ff', '#ffd9d2', '#cfe6ff', '#d3f1e3', '#ffe9c6', '#ffd6ea', '#dfe6ee', '#e6f0c2'],
  wide: [0, 1, 2], nose: [0, 1, 2], mouth: ['smile', 'open', 'soft'],
};
const rad = d => d * Math.PI / 180, mix = (a, b, t) => a + (b - a) * t, step = (a, b, x) => { const t = Math.min(1, Math.max(0, (x - a) / (b - a))); return t * t * (3 - 2 * t); };
const luck = n => { let s = n >>> 0; return () => { s = s + 0x6d2b79f5 >>> 0; let t = Math.imul(s ^ s >>> 15, 1 | s); t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; }; };

// the head is one rule for how far its surface lies from the middle in each direction; hair, beard and hats lie on it as a layer whose thickness is a rule too, so that they fit every head
function head(p) {
  const w = [.87, .92, .97][p.wide] ?? .92;
  return d => { const low = step(.1, -.9, d.y), e = 2 + low * .55, cheek = Math.exp(-((d.y + .36) ** 2) / .06) * .035; return Math.pow(Math.pow(Math.abs(d.x) / (w * (1 - low * .07) + cheek), e) + Math.pow(Math.abs(d.y) / (d.y > 0 ? 1.0 : .93), e) + Math.pow(Math.abs(d.z) / .9, e), -1 / e); };
}
const ball = new T.IcosahedronGeometry(1, 48);
function layer(far, thick, material) {
  const g = ball.clone(), a = g.attributes.position, d = new T.Vector3();
  for (let i = 0; i < a.count; i++) { d.fromBufferAttribute(a, i).normalize(); const r = far(d) + (thick ? thick(d, Math.atan2(Math.abs(d.x), d.z) / Math.PI * 180, Math.asin(d.y) / Math.PI * 180) : 0); a.setXYZ(i, d.x * r, d.y * r, d.z * r); }
  return new T.Mesh(smooth(g), material);
}
function smooth(g) {                                       // one normal for every place, so that no edge of a triangle is seen
  const a = g.attributes.position, n = new Map(), key = i => `${a.getX(i).toFixed(4)},${a.getY(i).toFixed(4)},${a.getZ(i).toFixed(4)}`, A = new T.Vector3(), B = new T.Vector3(), C = new T.Vector3();
  for (let i = 0; i < a.count; i += 3) { A.fromBufferAttribute(a, i); B.fromBufferAttribute(a, i + 1).sub(A); C.fromBufferAttribute(a, i + 2).sub(A); B.cross(C); for (let k = 0; k < 3; k++) { const q = key(i + k); (n.get(q) || n.set(q, new T.Vector3()).get(q)).add(B); } }
  const out = new Float32Array(a.count * 3); for (let i = 0; i < a.count; i++) n.get(key(i)).clone().normalize().toArray(out, i * 3);
  g.setAttribute('normal', new T.BufferAttribute(out, 3)); return g;
}
const skinny = c => new T.MeshPhysicalMaterial({ color: c, roughness: .56, sheen: .5, sheenColor: new T.Color(c).lerp(new T.Color('#ff9a80'), .5), sheenRoughness: .5, clearcoat: .12, clearcoatRoughness: .5 });
const hairy = c => new T.MeshPhysicalMaterial({ color: c, roughness: .5, sheen: .6, sheenColor: new T.Color(c).lerp(new T.Color('#fff'), .35), sheenRoughness: .4, clearcoat: .2, clearcoatRoughness: .4 });
const plain = (c, r = .5, more = {}) => new T.MeshPhysicalMaterial({ color: c, roughness: r, ...more });
const put = (to, geometry, material, at = [0, 0, 0], scale = 1, turn = [0, 0, 0]) => { const m = new T.Mesh(geometry, material); m.position.set(...at); Array.isArray(scale) ? m.scale.set(...scale) : m.scale.setScalar(scale); m.rotation.set(...turn); to.add(m); return m; };
function tube(points, thick, material, to, taper = true) {
  const c = new T.CatmullRomCurve3(points.map(q => new T.Vector3(...q))), n = 40, g = new T.TubeGeometry(c, n, 1, 14, false), a = g.attributes.position, m = new T.Vector3(), v = new T.Vector3();
  for (let i = 0; i <= n; i++) { const t = i / n, r = thick * (taper ? Math.pow(Math.sin(Math.PI * (.08 + .84 * t)), .55) : 1); c.getPointAt(t, m); for (let k = 0; k <= 14; k++) { const q = i * 15 + k; v.fromBufferAttribute(a, q).sub(m).multiplyScalar(r).add(m); a.setXYZ(q, v.x, v.y, v.z); } }
  const o = new T.Mesh(g, material); to.add(o); for (const e of [0, 1]) put(to, new T.SphereGeometry(thick * (taper ? .5 : 1), 14, 10), material, c.getPointAt(e).toArray()); return o;
}

// how high the hair begins at each angle from the front (0) to the back (180)
const line = (front, side, back, turn = 62) => az => az < turn ? mix(front, side, step(turn * .55, turn, az)) : mix(side, back, step(turn + 18, 150, az));
const strands = (d, n, deep) => deep * Math.sin(Math.atan2(d.x, d.y * .6 + .5) * n + d.z * 5) + deep * .5 * Math.sin(d.x * 23 + d.z * 17);
function hair(p, far, on) {
  const m = hairy(p.colour), some = luck(p.seed || 7), covered = p.hat !== 'none', kind = p.hair, v = new T.Vector3();
  const cover = (h, thick, more = () => 0) => on.add(layer(far, (d, az, el) => { const k = step(h(az) - 3, h(az) + 9, el); return k ? k * (covered ? Math.min(.05, thick) : thick + more(d, az, el)) - (1 - k) * .03 : -.03; }, m));
  const blobs = (h, n, size, out) => { const g = new T.IcosahedronGeometry(1, 4); for (let i = 0; i < n; i++) { const y = 1 - 2 * (i + .5) / n, a = i * 2.39996, r = Math.sqrt(1 - y * y); v.set(r * Math.sin(a), y, r * Math.cos(a)); const az = Math.atan2(Math.abs(v.x), v.z) / Math.PI * 180, el = Math.asin(y) / Math.PI * 180; if (el < h(az) + 5 || covered && el > 12) continue; const q = far(v) + out * (.8 + .4 * some()), s = size * (.8 + .45 * some()); put(on, g, m, [v.x * q, v.y * q, v.z * q], [s, s * .95, s]); } };
  const fall = (to, wave, thick, n = 17) => { for (let i = 0; i < n; i++) { const a = mix(68, 292, i / (n - 1)), s = Math.sin(rad(a)), c = Math.cos(rad(a)), w = wave * (some() - .5) * 2, end = to * (.93 + .12 * some()), f = .97; tube([[s * .6, .74, c * .55 - .05], [s * f, .3, c * .9 - .04], [s * (f + .06) + w * .1, -.3, c * .86 - .06], [s * (f + .02) - w * .14, mix(-.3, end, .55), c * .8 - .08], [s * (f - .04) + w * .12, end, c * .74 - .05]], thick * (.9 + .25 * some()), m, on); } };
  const woman = line(41, -2, -42, 72), man = line(43, 6, -30);
  if (kind === 'bald') return; 
  if (kind === 'crop') return cover(man, .045);
  if (kind === 'short') return cover(man, .1, (d, az, el) => .08 * step(20, 80, el) + strands(d, 15, .012));
  if (kind === 'side') return cover(az => man(az) - 2, .1, (d, az, el) => (d.x > -.28 ? .17 * step(.0, .5, d.z + d.y * .6) * step(25, 60, el) * (1 - .35 * step(.2, .9, d.x)) : .03) - .07 * Math.exp(-((d.x + .3) ** 2) / .002) + strands(d, 13, .014));
  if (kind === 'quiff') return cover(man, .07, (d, az, el) => .2 * Math.exp(-((az / 60) ** 2)) * step(30, 58, el) * (1 - step(60, 88, el) * .55) + .1 * step(40, 85, el) + strands(d, 12, .018));
  if (kind === 'curls') { cover(man, .07); return blobs(man, 620, .1, .11); }
  if (kind === 'afro') { cover(woman, .2); return blobs(line(38, -6, -40), 1100, .115, .31); }
  if (kind === 'ringlets') { cover(woman, .08); blobs(woman, 620, .105, .12); for (let i = 0; i < 46; i++) { const a = mix(70, 290, i / 45) + 6 * (some() - .5), s = Math.sin(rad(a)), c = Math.cos(rad(a)), r = .98 + .1 * some(), long = 10 + Math.floor(some() * 4); for (let k = 0; k < long; k++) put(on, new T.IcosahedronGeometry(1, 3), m, [s * (r + .03 * Math.sin(k * 2.1 + i)) + .03 * Math.cos(k * 2 + i), .22 - k * .115, c * (r - .12) - .03], .108 * (1 - k * .02)); } return; }
  const parted = (d, az, el) => .05 * step(20, 70, el) - .05 * Math.exp(-((d.x - .06) ** 2) / .0012) * step(.0, .4, d.z + d.y * .5) + strands(d, 16, .012);
  cover(kind === 'bun' || kind === 'tail' ? line(42, 4, -38, 70) : woman, .09, parted);
  if (covered && ['bun', 'tail'].includes(kind)) { fall(-.95, .2, .15); return; }
  if (kind === 'long') fall(-1.28, .15, .17);
  if (kind === 'waves') fall(-1.18, 1.15, .18, 19);
  if (kind === 'bob') fall(-.62, .1, .18);
  if (kind === 'bun') { const b = [.0, 1.14, -.2]; put(on, new T.SphereGeometry(.31, 40, 30), m, b, [1, .88, 1]); for (let i = 0; i < 5; i++) put(on, new T.TorusGeometry(.25 + .03 * (i % 2), .085, 14, 40), m, b, 1, [rad(90 + 26 * (i - 2)), rad(18 * (i - 2)), 0]); put(on, new T.TorusGeometry(.22, .045, 12, 40), plain(p.top, .5), [0, .95, -.16], 1, [rad(90), 0, 0]); }
  if (kind === 'tail') { tube([[.25, .8, -.75], [.78, .78, -.72], [1.1, .25, -.5], [1.08, -.45, -.25], [.98, -.95, -.05]], .23, m, on); put(on, new T.TorusGeometry(.15, .05, 12, 30), plain(p.top, .5), [.55, .84, -.74], 1, [0, rad(80), rad(10)]); }
  if (['bun', 'tail', 'bob', 'long', 'waves'].includes(kind) && !covered) for (const s of [-1, 1]) tube([[s * .08, .93, .5], [s * .5, .7, .68], [s * .84, .28, .5], [s * .95, -.14, .3]], .085, m, on);
}
function beard(p, far, on) {
  const m = hairy(new T.Color(p.colour).lerp(new T.Color(p.skin), p.beard === 'stubble' ? .55 : .05)), lips = (d, grow = 1) => Math.exp(-((d.x / (.27 * grow)) ** 4) - (((d.y + .475) / (.1 * grow)) ** 4)), t = { stubble: .012, short: .055, full: .15 }[p.beard];
  if (t) on.add(layer(far, (d, az, el) => { const top = az < 30 ? -19 : mix(-19, 12, step(30, 78, az)), k = (1 - step(top - 6, top + 2, el)) * (1 - step(84, 98, az)) * (1 - lips(d) * (t > .02 ? 1 : .9)); return k > .01 ? k * (t * (1 + .55 * step(-20, -60, el)) + strands(d, 14, t * .09)) - (1 - k) * .03 : -.03; }, m));
  if (p.beard === 'goatee') on.add(layer(far, (d, az, el) => { const k = (1 - step(.17, .27, Math.abs(d.x))) * (1 - step(-38, -31, el)) * step(-82, -70, el); return k ? .1 * k - (1 - k) * .03 : -.03; }, m));
  if (['short', 'full', 'moustache', 'goatee'].includes(p.beard)) for (const s of [-1, 1]) tube([[s * .02, -.285, .965], [s * .14, -.3, .955], [s * .27, -.35, .9], [s * .33, -.41, .84]], p.beard === 'moustache' ? .066 : .055, m, on);
}
function build(p) {
  const all = new T.Group(), on = new T.Group(), far = head(p), skin = skinny(p.skin), at = (x, y) => { const d = new T.Vector3(x, y, Math.sqrt(Math.max(0, 1 - x * x - y * y))).normalize(); return d.multiplyScalar(far(d)); }; all.add(on);
  on.add(layer(far, d => { let t = 0; for (const s of [-1, 1]) t -= .05 * Math.exp(-((d.x - s * .34) ** 2) / .022 - ((d.y - .06) ** 2) / .016) * (d.z > 0); return t; }, skin));
  for (const s of [-1, 1]) {
    put(on, new T.SphereGeometry(.2, 30, 24), skin, [s * ([.87, .92, .97][p.wide] + .03), -.06, -.02], [.5, 1, .75], [0, s * .35, 0]); put(on, new T.SphereGeometry(.12, 24, 18), plain(new T.Color(p.skin).lerp(new T.Color('#a2452d'), .28), .7), [s * ([.87, .92, .97][p.wide] + .1), -.06, .04], [.35, .95, .7], [0, s * .5, 0]);
    const eye = new T.Group(); eye.position.set(s * .33, .03, .735); eye.rotation.y = s * .12; on.add(eye);
    put(eye, new T.SphereGeometry(.17, 40, 30), plain('#ffffff', .15, { clearcoat: 1, clearcoatRoughness: .05 }), [0, 0, 0], [1, 1.1, .78]);
    put(eye, new T.SphereGeometry(.118, 36, 26), plain(p.eyes, .25, { clearcoat: 1 }), [-s * .022, -.004, .085], [1, 1.06, .52]); put(eye, new T.SphereGeometry(.07, 30, 20), plain('#0b0706', .1, { clearcoat: 1 }), [-s * .024, -.004, .124], [1, 1.06, .42]);
    put(eye, new T.SphereGeometry(.027, 16, 12), new T.MeshBasicMaterial({ color: '#fff' }), [.03, .05, .152]); put(eye, new T.SphereGeometry(.012, 12, 8), new T.MeshBasicMaterial({ color: '#fff' }), [-.045, -.04, .15]);
    put(eye, new T.SphereGeometry(.19, 40, 20, 0, Math.PI * 2, 0, rad(62)), skin, [0, .004, -.006], [1.02, 1.1, .82], [-.34, 0, 0]);                       // the lid
    const dark = plain('#1a100b', .6); tube([[-.17, .035, .06], [-.1, .122, .105], [0, .155, .115], [.1, .122, .105], [.17, .035, .06]], p.lashes ? .019 : .011, dark, eye);
    if (p.lashes) for (let i = 0; i < 3; i++) tube([[s * (.11 + i * .025), .115 - i * .03, .1 - i * .01], [s * (.17 + i * .026), .165 - i * .04, .11]], .01, dark, eye);
    const brow = hairy(new T.Color(p.colour).lerp(new T.Color('#3a2418'), p.colour > '#b' ? .45 : 0)), b = p.lashes ? .03 : .045; tube([[s * .15, .335, .885], [s * .32, .375, .84], [s * .5, .305, .73]], b, brow, on);
    put(on, new T.SphereGeometry(.15, 24, 18), new T.MeshBasicMaterial({ color: '#ff6f61', transparent: true, opacity: .0 }), [s * .5, -.25, .7]);
  }
  const n = [.1, .118, .137][p.nose] ?? .118; put(on, new T.SphereGeometry(n, 32, 24), skinny(new T.Color(p.skin).lerp(new T.Color('#e8674d'), .1)), [0, -.17, .93], [1.08, .88, .95]); for (const s of [-1, 1]) put(on, new T.SphereGeometry(n * .55, 24, 18), skin, [s * n * .85, -.195, .9], [1, .8, .9]);
  const lip = plain(p.lashes ? new T.Color('#c8505a').lerp(new T.Color(p.skin), .18) : new T.Color(p.skin).lerp(new T.Color('#8c2f2a'), .42), .4, { clearcoat: .4 });
  if (p.mouth === 'open') {
    const g = new T.Shape(); g.moveTo(-.25, .05); g.quadraticCurveTo(0, -.02, .25, .05); g.quadraticCurveTo(.2, -.19, 0, -.2); g.quadraticCurveTo(-.2, -.19, -.25, .05); const t = new T.Shape(); t.moveTo(-.215, .032); t.quadraticCurveTo(0, -.03, .215, .032); t.quadraticCurveTo(.19, -.055, 0, -.085); t.quadraticCurveTo(-.19, -.055, -.215, .032);
    const bend = (shape, lift) => { const q = new T.ShapeGeometry(shape, 24), a = q.attributes.position; for (let i = 0; i < a.count; i++) { const x = a.getX(i), y = a.getY(i) - .44, s = at(x, y); a.setXYZ(i, s.x, s.y, s.z + lift); } q.computeVertexNormals(); return q; };
    put(on, bend(g, .012), new T.MeshBasicMaterial({ color: '#5a1418', side: 2 })); put(on, bend(t, .02), new T.MeshBasicMaterial({ color: '#ffffff', side: 2 }));
    tube([-.25, -.13, 0, .13, .25].map(x => { const s = at(x, -.44 + .05 - .07 * (1 - (x / .25) ** 2) + .035); return [s.x, s.y, s.z + .005]; }), .02, lip, on); tube([-.25, -.17, 0, .17, .25].map(x => { const s = at(x, -.44 + .05 - .25 * Math.sqrt(1 - (x / .2501) ** 2)); return [s.x, s.y, s.z + .005]; }), .026, lip, on);
  } else { const w = p.mouth === 'soft' ? .17 : .25, c = p.mouth === 'soft' ? .05 : .1; tube([-1, -.5, 0, .5, 1].map(x => { const s = at(x * w, -.46 + c * x * x); return [s.x, s.y, s.z + .004]; }), p.lashes ? .036 : .027, lip, on); }
  hair(p, far, on); if (p.beard !== 'none') beard(p, far, on);
  if (p.glasses !== 'none') {
    const m = plain('#15151b', .25, { clearcoat: 1 }), r = .27;
    for (const s of [-1, 1]) { const g = new T.Group(); g.position.set(s * .335, .02, .965); g.rotation.y = s * .16; on.add(g); if (p.glasses === 'round') put(g, new T.TorusGeometry(r, .027, 16, 60), m); else { const k = [], a = .27, b = .225, c = .1; for (const [x, y, f] of [[a - c, b - c, 0], [-a + c, b - c, 90], [-a + c, -b + c, 180], [a - c, -b + c, 270]]) for (let i = 0; i <= 4; i++) k.push(new T.Vector3(x + c * Math.cos(rad(f + i * 22.5)), y + c * Math.sin(rad(f + i * 22.5)), 0)); put(g, new T.TubeGeometry(new T.CatmullRomCurve3(k, true, 'catmullrom', .2), 120, .03, 12, true), m); }
      put(g, new T.CircleGeometry(r * .95, 40), new T.MeshPhysicalMaterial({ color: '#dfeaff', transparent: true, opacity: .1, roughness: .05, clearcoat: 1 })); tube([[s * .6, .06, .9], [s * .85, .07, .55], [s * .97, .04, .05]], .022, m, on, false); }
    tube([[-.07, .05, .99], [0, .075, 1.01], [.07, .05, .99]], .024, m, on, false);
  }
  if (p.hat !== 'none') {
    const m = plain(p.cap || p.top, .75, { name: 'hat', sheen: .5, sheenColor: new T.Color('#fff'), sheenRoughness: .6 }), low = p.hat === 'cap' ? line(30, 20, 2, 80) : line(27, 14, -8, 80);
    on.add(layer(far, (d, az, el) => { const k = step(low(az) - 2, low(az) + 3, el); return k ? k * (p.hat === 'cap' ? .17 : .2 + .018 * Math.sin(Math.atan2(d.x, d.z) * 42) * (1 - step(60, 85, el))) - (1 - k) * .04 : -.04; }, m));
    if (p.hat === 'cap') { const g = new T.SphereGeometry(1, 60, 24, 0, Math.PI, 0, Math.PI), a = g.attributes.position; for (let i = 0; i < a.count; i++) { const x = a.getX(i), y = a.getY(i), z = a.getZ(i); a.setXYZ(i, x * .8, z * .0 + y * .035 - .12 * x * x - z * .1, z * .5); } g.computeVertexNormals(); put(on, g, m, [0, .56, .88], [1, 1, 1]); put(on, new T.SphereGeometry(.06, 20, 14), m, [0, 1.2, 0], [1, .6, 1]); }
    else on.add(layer(far, (d, az, el) => { const h = low(az), k = step(h - 3, h + 1, el) * (1 - step(h + 13, h + 17, el)); return k ? k * .26 + .012 * Math.sin(Math.atan2(d.x, d.z) * 50) - (1 - k) * .04 : -.04; }, m));
  }
  if (p.headset) {
    const m = plain('#23242c', .35, { clearcoat: .6 }), w = [.87, .92, .97][p.wide] + .09; const k = []; for (let i = 0; i <= 12; i++) { const a = Math.PI * i / 12; k.push([Math.cos(a) * (w + .05), .02 + Math.sin(a) * 1.24, .02]); } tube(k, .05, m, on, false);
    for (const s of [-1, 1]) { put(on, new T.CylinderGeometry(.21, .21, .14, 40), m, [s * (w + .06), -.05, .03], 1, [0, 0, rad(90)]); put(on, new T.TorusGeometry(.17, .06, 16, 40), plain('#3b3d49', .7), [s * (w - .01), -.05, .03], 1, [0, rad(90), 0]); }
    tube([[w + .06, -.18, .1], [w - .08, -.5, .5], [.42, -.6, .86]], .022, m, on, false); put(on, new T.SphereGeometry(.055, 20, 14), m, [.4, -.6, .88], [1.2, .9, .9]);
  }
  put(all, new T.CylinderGeometry(.36, .42, .6, 40), skin, [0, -1.02, -.08]);
  const cloth = plain(p.top, .8, { sheen: .5, sheenColor: new T.Color('#fff'), sheenRoughness: .7 }), g = new T.SphereGeometry(1, 60, 40), a = g.attributes.position; for (let i = 0; i < a.count; i++) { const y = a.getY(i); a.setXYZ(i, a.getX(i) * 1.12, y * .72, a.getZ(i) * .62); } g.computeVertexNormals();
  put(all, g, cloth, [0, -1.83, -.12]); put(all, new T.TorusGeometry(.44, .085, 18, 50), cloth, [0, -1.17, -.07], [1, 1, 1], [rad(82), 0, 0]);
  on.rotation.set(.03, -.1, .02); return all;
}

let stage;
function scene(size) {
  if (!stage) {
    const r = new T.WebGLRenderer({ antialias: true, alpha: true, preserveDrawingBuffer: true }); r.toneMapping = T.NeutralToneMapping ?? T.ACESFilmicToneMapping; r.toneMappingExposure = 1.08; r.shadowMap.enabled = true; r.shadowMap.type = T.PCFSoftShadowMap;
    const s = new T.Scene(), c = new T.PerspectiveCamera(25.5, 1, .1, 30); c.position.set(0, -.02, 7.1); c.lookAt(0, -.06, 0);
    s.add(new T.HemisphereLight('#ffffff', '#d8b8a8', 1.55)); const key = new T.DirectionalLight('#fff4e6', 2.5); key.position.set(-2.4, 3.2, 4.6); key.castShadow = true; key.shadow.mapSize.set(2048, 2048); key.shadow.radius = 9; key.shadow.bias = -.0012; key.shadow.normalBias = .03; Object.assign(key.shadow.camera, { left: -2.4, right: 2.4, top: 2.4, bottom: -2.8 }); s.add(key);
    const fill = new T.DirectionalLight('#dfe6ff', .9); fill.position.set(3.4, .6, 3.2); s.add(fill); const rim = new T.DirectionalLight('#ffffff', 2.2); rim.position.set(1.8, 2.6, -3.4); s.add(rim); stage = { r, s, c };
  }
  stage.r.setPixelRatio(1); stage.r.setSize(size, size, false); return stage;
}
export function draw(parts, size = 320) {                   // gives a canvas: the pastel round with the head in it
  const p = { ...parts }, { r, s, c } = scene(size * 2), who = build(p); who.traverse(o => { if (o.isMesh && !o.material.transparent) { o.castShadow = o.material.name !== 'hat'; o.receiveShadow = true; } }); s.add(who); r.render(s, c); s.remove(who);
  who.traverse(o => { if (o.isMesh) { if (o.geometry !== ball) o.geometry.dispose(); o.material.dispose(); } });
  const out = document.createElement('canvas'); out.width = out.height = size; const x = out.getContext('2d'), m = size / 2; x.imageSmoothingQuality = 'high'; x.beginPath(); x.arc(m, m, m, 0, 7); x.clip();
  const g = x.createRadialGradient(m, m * .7, 0, m, m, m); g.addColorStop(0, `#${new T.Color(p.ground).lerp(new T.Color('#fff'), .45).getHexString()}`); g.addColorStop(1, p.ground); x.fillStyle = g; x.fillRect(0, 0, size, size); x.drawImage(r.domElement, 0, 0, size, size); return out;
}
