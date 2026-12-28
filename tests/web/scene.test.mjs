// The 3D view, with the real three.js: only the drawing itself and the files are replaced.
import assert from 'node:assert/strict';
import { beforeEach, test } from 'node:test';
import { Clock, load, setGlobal } from './browser.mjs';
import { Element } from './dom.mjs';
import { facts } from './facts.mjs';

const { model, poses } = facts;
const FAKES = {
  three: `export * from 'three';
    export class WebGLRenderer {
      constructor() { Object.assign(this, { domElement: { canvas: true }, frames: 0 }); }
      setPixelRatio(ratio) { this.ratio = ratio; }
      setSize(w, h) { this.size = [w, h]; }
      render(scene, camera) { this.frames++; scene.updateMatrixWorld(); camera.updateMatrixWorld(); }
    }`,
  'three/addons/OrbitControls.js': `import * as THREE from 'three';
    globalThis.THREE = THREE;
    export class OrbitControls {
      constructor(camera) { this.camera = camera; this.target = new THREE.Vector3(); }
      update() { this.camera.lookAt(this.target); }
    }`,
  'three/addons/STLLoader.js': 'export class STLLoader { loadAsync(url) { return globalThis.readShape(url); } }',
};
const PRODUCT = 'm5stack', OWN = model.default_profile;

const { RobotScene } = await load('scene.js', FAKES);
let clock, host, files, resized, observed, scene;

beforeEach(() => {
  clock = new Clock();
  files = [];
  host = new Element('div');
  Object.assign(host, { clientWidth: 400, clientHeight: 200 });
  setGlobal('window', { devicePixelRatio: 3 });
  setGlobal('ResizeObserver', class {
    constructor(changed) { resized = changed; }
    observe(element) { observed = element; }
  });
  // A box of 40 x 30 x 20 mm in the units of the files, not around its origin
  setGlobal('readShape', async (url) => {
    files.push(url);
    const size = 0.001 / model.mesh_scale;
    return new THREE.BoxGeometry(40 * size, 30 * size, 20 * size).translate(5 * size, 3 * size, 10 * size);
  });
  scene = new RobotScene(host);
});

const near = (a, b, within = 1e-6) => [...a].forEach((v, i) => assert.ok(Math.abs(v - [...b][i]) <= within, `${[...a]} is not ${[...b]}`));
const place = (object) => { scene.scene.updateMatrixWorld(true); return new THREE.Vector3().setFromMatrixPosition(object.matrixWorld); };
const direction = (object, axis) => { scene.scene.updateMatrixWorld(true); return new THREE.Vector3(...axis).transformDirection(object.matrixWorld); };
const faces = () => scene.headGroup.children.filter((o) => o.material?.map);

for (const { profile, pan, tilt, position, rotation, gaze } of poses) {
  test(`${profile}: the head is where MuJoCo has it (${pan.toFixed(2)}, ${tilt.toFixed(2)})`, async () => {
    await scene.build(model, profile);
    scene.setAngles(pan, tilt);
    near(place(scene.headGroup), position);
    [[1, 0, 0], [0, 1, 0], [0, 0, 1]].forEach((axis, i) => near(direction(scene.headGroup, axis), [rotation[i], rotation[3 + i], rotation[6 + i]]));
    near(place(scene.gazeArrow), position);
    near(direction(scene.gazeArrow, [0, 1, 0]), gaze); // an ArrowHelper points along its y
  });
}

test('angles from before the shape are kept', async () => {
  const { pan, tilt, position } = poses[1];
  scene.setAngles(pan, tilt);
  await scene.build(model, poses[1].profile);
  near(place(scene.headGroup), position);
});

test('each part has its file, place and turn', async () => {
  await scene.build(model, PRODUCT);
  const { shape } = model.profiles[PRODUCT];
  const parts = [[scene.baseGroup, shape.base], [scene.panGroup, shape.links.pan.parts], [scene.headGroup, shape.links.tilt.parts]];
  for (const [group, wanted] of parts) {
    wanted.forEach(({ mesh, pos, quat: [w, x, y, z] }, i) => {
      const it = group.children[i];
      assert.ok(files.includes(`/meshes/${mesh}`));
      near(it.position, pos);
      near([it.quaternion.x, it.quaternion.y, it.quaternion.z, it.quaternion.w], [x, y, z, w]);
      near(it.scale, Array(3).fill(model.mesh_scale));
      assert.ok(it.geometry.attributes.normal);
    });
  }
});

test('reads each file once, also when a profile comes back', async () => {
  await scene.build(model, PRODUCT);
  await scene.build(model, OWN);
  await scene.build(model, PRODUCT);
  assert.equal(new Set(files).size, files.length);
});

test('the same profile again is not built again', async () => {
  await scene.build(model, OWN);
  const head = scene.headGroup;
  await scene.build(model, OWN);
  assert.equal(scene.headGroup, head);
});

test('a change of the profile leaves nothing of the one before', async () => {
  await scene.build(model, OWN);
  const count = () => { let n = 0; scene.scene.traverse(() => n++); return n; };
  const [things, old] = [count(), scene.panGroup];
  let disposed = 0;
  scene.headMesh.material.addEventListener('dispose', () => disposed++);
  await scene.build(model, PRODUCT);
  assert.equal(old.parent, null);
  assert.equal(disposed, 1);
  await scene.build(model, OWN);
  assert.equal(count(), things);
});

test('the profile chosen last wins, however long the files take', async () => {
  const { readShape } = globalThis;
  const waiting = [];
  globalThis.readShape = async (url) => { await new Promise((go) => waiting.push(go)); return readShape(url); };
  const first = scene.build(model, PRODUCT);
  const slow = waiting.splice(0);
  const second = scene.build(model, OWN);
  waiting.forEach((go) => go());
  slow.slice(1).forEach((go) => go());
  slow[0]();
  await Promise.all([first, second]);
  const { base } = model.profiles[OWN].shape;
  assert.equal(scene.baseGroup.children.length, base.length);
  assert.equal(scene.shape, model.profiles[OWN].shape);
});

test('a file that could not be read is asked for again', async () => {
  const { readShape } = globalThis;
  globalThis.readShape = async () => { throw new Error('404'); };
  await assert.rejects(scene.build(model, OWN), /404/);
  globalThis.readShape = readShape;
  await scene.build(model, OWN);
  assert.ok(scene.headMesh);
});

test('a failure of a profile that is no longer wanted changes nothing', async () => {
  const { readShape } = globalThis;
  let fail;
  globalThis.readShape = () => new Promise((_, no) => { fail = () => no(new Error('late')); });
  const first = scene.build(model, PRODUCT);
  const failed = fail;
  globalThis.readShape = readShape;
  await scene.build(model, OWN).catch(() => {});
  failed();
  await assert.rejects(first, /late/);
  assert.equal(scene.shape, model.profiles[OWN].shape);
});

test('the face lies just before the front of the head', async () => {
  scene.attachFaceCanvas({ width: 320, height: 240 });
  await scene.build(model, OWN);
  const [face] = faces();
  const { width, height } = face.geometry.parameters;
  near([height / width], [0.75]);
  assert.ok(width < 0.04 && width > 0.02); // on the 40 mm of the shape
  const [head] = model.profiles[OWN].shape.links.tilt.parts;
  near(face.position, [head.pos[0] + 0.005, head.pos[1] + 0.003, head.pos[2] + 0.02 + 0.0025]);
  near(direction(face, [0, 0, 1]), direction(scene.headGroup, [0, 0, 1])); // looks ahead, not mirrored
});

test('the face of the product fills its screen, on black glass', async () => {
  await scene.build(model, PRODUCT);
  assert.equal(faces().length, 0);
  scene.attachFaceCanvas({ width: 320, height: 240 }); // also after the shape
  const [face] = faces();
  const { size, pos, glass } = model.profiles[PRODUCT].shape.screen;
  near([face.geometry.parameters.width, face.geometry.parameters.height], size);
  const plate = scene.headGroup.children[scene.headGroup.children.indexOf(face) - 1];
  near(plate.position, pos);
  plate.geometry.computeBoundingBox();
  const { min, max } = plate.geometry.boundingBox;
  near([min.x, min.y, max.x, max.y], [-glass / 2, -glass / 2, glass / 2, glass / 2], 1e-5);
  const corners = plate.geometry.attributes.position;
  let reach = 0; // of the round corners
  for (let i = 0; i < corners.count; i++) reach = Math.max(reach, Math.hypot(corners.getX(i), corners.getY(i)));
  assert.ok(reach < (glass / 2) * Math.SQRT2 * 0.98 && reach > (glass / 2) * 1.2, `${reach}`);
  assert.ok(face.position.z > plate.position.z && face.position.z - plate.position.z < 0.001);
  assert.equal(scene.faceTexture.colorSpace, THREE.SRGBColorSpace);
});

test('the screen is bright until told otherwise', async () => {
  scene.attachFaceCanvas({});
  await scene.build(model, OWN);
  assert.equal(faces()[0].material.color.r, 1);
});

test('everything is in the picture, under light', async () => {
  await scene.build(model, OWN);
  const seen = new Set();
  scene.scene.traverse((o) => seen.add(o));
  for (const it of [scene.baseGroup, scene.panGroup, scene.headGroup, scene.gazeMarker, scene.gazeArrow]) assert.ok(seen.has(it));
  assert.ok([...seen].filter((o) => o.isLight).length >= 2);
});

test('there is one face after a change of the profile', async () => {
  scene.attachFaceCanvas({});
  await scene.build(model, OWN);
  await scene.build(model, PRODUCT);
  assert.equal(faces().length, 1);
  assert.equal(faces()[0].material.map, scene.faceTexture);
});

test('the brightness of the screen, which never gets quite dark', async () => {
  scene.setBrightness(0);
  scene.attachFaceCanvas({});
  await scene.build(model, OWN);
  const shade = () => faces()[0].material.color.r;
  assert.ok(shade() > 0.1 && shade() < 0.2);
  scene.setBrightness(0.5);
  const half = shade();
  scene.setBrightness(1);
  assert.equal(shade(), 1);
  assert.ok(half > 0.2 && half < 1);
  await scene.build(model, PRODUCT);
  assert.equal(shade(), 1);
});

const LEDS = Array.from({ length: 12 }, (_, i) => (i === 3 ? [0, 0, 0] : [i * 20, i === 4 ? 1 : 255, 0]));

for (const when of ['before', 'after']) {
  test(`the LEDs, told ${when} the shape is there`, async () => {
    if (when === 'before') scene.setLeds(LEDS);
    await scene.build(model, PRODUCT);
    if (when === 'after') scene.setLeds(LEDS);
    scene.setLeds(LEDS);
    assert.equal(scene.ledMeshes.length, 12);
    const [left, right] = model.profiles[PRODUCT].shape.light_bars;
    scene.ledMeshes.forEach((mesh, i) => {
      const bar = i < 6 ? left : right;
      const front = bar.pos[2] + bar.length / 2; // the first of each row is in front
      near(mesh.position, [bar.pos[0], bar.pos[1], front - (((i % 6) + 0.5) * bar.length) / 6]);
      near([mesh.geometry.parameters.depth], [bar.length / 6]);
      assert.equal(mesh.visible, i !== 3);
      const { r, g, b } = mesh.material.color.clone().convertLinearToSRGB();
      if (i !== 3) near([r, g, b], [(i * 20) / 255, i === 4 ? 1 / 255 : 1, 0], 1e-3);
      const outside = direction(mesh, [0, 1, 0]).transformDirection(scene.headGroup.matrixWorld.clone().invert());
      near(outside, [Math.sign(bar.pos[0]) * Math.SQRT1_2, Math.SQRT1_2, 0]);
    });
  });
}

test('a body without LEDs, and one that has not told them', async () => {
  await scene.build(model, OWN);
  scene.setLeds(LEDS);
  assert.equal(scene.ledMeshes.length, 0);
  scene.setLeds([]);
  await scene.build(model, PRODUCT);
  assert.equal(scene.ledMeshes.length, 12); // those it knew
});

test('the point to look at shows only in that mode', () => {
  assert.equal(scene.gazeMarker.visible, false);
  scene.setGazeMode(true);
  scene.setGazeTarget(0.1, 0.2, 0.3);
  assert.equal(scene.gazeMarker.visible, true);
  near(scene.gazeMarker.position, [0.1, 0.2, 0.3]);
  scene.setGazeMode(false);
  assert.equal(scene.gazeMarker.visible, false);
});

test('a click finds the floor under it, or nothing in the sky', () => {
  clock.frame();
  const { camera } = scene;
  const point = scene.pickGround(0, 0);
  // the camera looks at (0, 0, 0.08); the same line goes on to the floor
  const beyond = camera.position.z / (camera.position.z - 0.08);
  near(point, [camera.position.x * (1 - beyond), camera.position.y * (1 - beyond), 0]);
  near(scene.pickGround(0.3, -0.4).project(camera).toArray().slice(0, 2), [0.3, -0.4]);
  assert.equal(scene.pickGround(0, 1), null);
});

test('z is up, as in MuJoCo, and the grid lies on the floor', () => {
  assert.deepEqual(scene.camera.up.toArray(), [0, 0, 1]);
  const grid = scene.scene.children.find((o) => o.type === 'GridHelper');
  near(direction(grid, [0, 1, 0]).toArray().map(Math.abs), [0, 0, 1]);
});

test('the picture follows the size of its place', () => {
  const { renderer, camera } = scene;
  assert.equal(observed, host);
  assert.ok(host.childNodes.includes(renderer.domElement));
  assert.deepEqual([renderer.size, camera.aspect, renderer.ratio], [[400, 200], 2, 2]);
  Object.assign(host, { clientWidth: 300, clientHeight: 300 });
  resized();
  assert.deepEqual([renderer.size, camera.aspect], [[300, 300], 1]);
  assert.equal(camera.projectionMatrix.elements[0], camera.projectionMatrix.elements[5]);
  for (const size of [{ clientWidth: 0 }, { clientWidth: 300, clientHeight: 0 }]) {
    Object.assign(host, size);
    resized();
    assert.deepEqual([renderer.size, camera.aspect], [[300, 300], 1]);
  }
});

test('draws every frame, with the newest face', () => {
  scene.attachFaceCanvas({});
  const { version } = scene.faceTexture;
  for (let i = 1; i <= 3; i++) {
    clock.frame(i * 16);
    assert.deepEqual([scene.renderer.frames, scene.faceTexture.version - version], [i, i]);
  }
});
