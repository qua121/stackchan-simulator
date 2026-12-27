// scene.js — three.js シーン構築 / 順運動学 (FK) / STL読込 / 注視レイ
import * as THREE from 'three';
import { STLLoader } from 'three/addons/STLLoader.js';
import { OrbitControls } from 'three/addons/OrbitControls.js';

// 顔スクリーンのアスペクト比 (240/320 = 4:3 の縦/横)
const H_RATIO = 240 / 320;

// body_quat は (w, x, y, z) 順。THREE.Quaternion は (x, y, z, w) 順なので変換する。
function quatFromWXYZ([w, x, y, z]) {
  return new THREE.Quaternion(x, y, z, w);
}

function axisAngleQuat(axis, angle) {
  const a = new THREE.Vector3(axis[0], axis[1], axis[2]).normalize();
  return new THREE.Quaternion().setFromAxisAngle(a, angle);
}

export class RobotScene {
  constructor(host) {
    this.host = host;
    this.model = null;          // /api/model のメタデータ
    this.panAngle = 0;
    this.tiltAngle = 0;
    this.gazeMode = false;

    this.geometries = new Map(); // STL の読込結果（構成を戻したときに使い回す）
    this.shape = null;          // 表示中の形 (profiles[].shape)

    this._initThree();
    this._animate = this._animate.bind(this);
    requestAnimationFrame(this._animate);

    this._ro = new ResizeObserver(() => this._resize());
    this._ro.observe(host);
  }

  _initThree() {
    const w = this.host.clientWidth || 800;
    const h = this.host.clientHeight || 600;

    this.scene = new THREE.Scene();
    this.scene.background = new THREE.Color(0x10141b);

    // MuJoCo は z-up。カメラの up も z にする。
    this.camera = new THREE.PerspectiveCamera(45, w / h, 0.01, 50);
    this.camera.up.set(0, 0, 1);
    this.camera.position.set(0.35, -0.35, 0.25);

    this.renderer = new THREE.WebGLRenderer({ antialias: true });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    this.renderer.setSize(w, h);
    this.host.appendChild(this.renderer.domElement);

    this.controls = new OrbitControls(this.camera, this.renderer.domElement);
    this.controls.enableDamping = true;
    this.controls.target.set(0, 0, 0.08);
    this.controls.update();

    // ライティング
    this.scene.add(new THREE.AmbientLight(0xffffff, 0.55));
    const key = new THREE.DirectionalLight(0xffffff, 1.1);
    key.position.set(0.3, -0.4, 0.6);
    this.scene.add(key);
    const fill = new THREE.DirectionalLight(0x88aaff, 0.4);
    fill.position.set(-0.3, 0.3, 0.2);
    this.scene.add(fill);

    // 床グリッド (z=0 平面)。GridHelper は xz 平面なので x 軸まわりに回し xy 平面へ。
    const grid = new THREE.GridHelper(1, 20, 0x3a4655, 0x222a35);
    grid.rotation.x = Math.PI / 2;
    this.scene.add(grid);

    const axes = new THREE.AxesHelper(0.08);
    this.scene.add(axes);

    // ルート階層
    this.baseGroup = new THREE.Group();
    this.panGroup = new THREE.Group();
    this.headGroup = new THREE.Group();
    this.scene.add(this.baseGroup);

    this.loader = new STLLoader();

    // 注視ターゲットマーカー
    this.gazeMarker = new THREE.Mesh(
      new THREE.SphereGeometry(0.008, 16, 16),
      new THREE.MeshBasicMaterial({ color: 0x38d39f })
    );
    this.gazeMarker.visible = false;
    this.scene.add(this.gazeMarker);

    // 床面ピッキング用の不可視平面 (z=0)
    this._pickPlane = new THREE.Plane(new THREE.Vector3(0, 0, 1), 0);
    this._raycaster = new THREE.Raycaster();
  }

  _meshMaterial(color) {
    return new THREE.MeshStandardMaterial({
      color, metalness: 0.25, roughness: 0.6, flatShading: false,
    });
  }

  // /api/model の構成 (profiles[profileKey]) の形で階層を構築する。
  build(model, profileKey) {
    const shape = model.profiles[profileKey].shape;
    if (shape !== this.shape) {
      this.model = model;
      this.shape = shape;
      this._building = this._build(shape).catch((e) => {
        if (shape === this.shape) this.shape = null; // 選び直せば再び読み込む
        throw e;
      });
    }
    return this._building;
  }

  async _build(shape) {

    const { pan, tilt } = shape.links;
    const loaded = await Promise.all(
      [shape.base, pan.parts, tilt.parts].map((parts) => this._loadParts(parts))
    );
    if (shape !== this.shape) return; // 読込中に別の構成へ切り替わった
    const [baseGeoms, panGeoms, headGeoms] = loaded;

    this._clearGroup(this.baseGroup);
    this._clearGroup(this.panGroup);
    this.scene.remove(this.panGroup);
    this.panGroup = new THREE.Group();
    this.headGroup = new THREE.Group();

    // --- base ---
    this._addParts(this.baseGroup, shape.base, baseGeoms, 0x9fb0c4);

    // --- pan ---
    this._panFixedQuat = quatFromWXYZ(pan.body_quat);
    this._panAxis = pan.joint_axis;
    this.panGroup.position.set(...pan.body_pos);
    this._addParts(this.panGroup, pan.parts, panGeoms, 0x6f7d90);

    // --- tilt / head ---
    this._tiltFixedQuat = quatFromWXYZ(tilt.body_quat);
    this._tiltAxis = tilt.joint_axis;
    this.headGroup.position.set(...tilt.body_pos);
    [this.headMesh] = this._addParts(this.headGroup, tilt.parts, headGeoms, 0xc4ccd6);
    this._addLeds(shape.light_bars);
    this._addFace();

    // 階層: scene -> baseGroup ; scene -> panGroup -> headGroup
    // pan/head はベース原点 (ワールド原点) を基準にした body_pos を持つため
    // panGroup はシーン直下に置く。
    this.panGroup.add(this.headGroup);
    this.scene.add(this.panGroup);

    // 注視レイ (頭部ローカル +z = gaze_axis_local)
    this._gazeAxisLocal = new THREE.Vector3(...this.model.gaze_axis_local).normalize();
    this.gazeArrow = new THREE.ArrowHelper(
      this._gazeAxisLocal.clone(),
      new THREE.Vector3(0, 0, 0),
      0.18,
      0x38d39f,
      0.03,
      0.02
    );
    this.headGroup.add(this.gazeArrow);

    this._applyAngles();
    this._frameRobot();
  }

  _frameRobot() {
    this.controls.target.set(0, 0, 0.06);
    this.controls.update();
  }

  // 顔(FaceRenderer の canvas)を 3D ヘッドのスクリーン面(+z)に貼り付ける。
  // 組み立て後の実機のように、顔は頭部と一体で pan/tilt に追従する。
  attachFaceCanvas(canvas) {
    this.faceTexture = new THREE.CanvasTexture(canvas);
    this.faceTexture.colorSpace = THREE.SRGBColorSpace;
    this._addFace();
  }

  // 画面の明るさ(0〜1)。最小でも顔が見えるように、少し明るさを残す。
  setBrightness(value) {
    this.brightness = value;
    this.faceMaterial?.color.setScalar(0.15 + 0.85 * value);
  }

  _addFace() {
    if (!this.headMesh || !this.faceTexture) return;
    const { screen } = this.shape;
    if (screen) {
      this._addGlass(screen);
      this._addFaceMesh(...screen.size, screen.pos, 0.0003);
      return;
    }
    this.headMesh.geometry.computeBoundingBox();
    const bb = this.headMesh.geometry.boundingBox;
    const s = this.model.mesh_scale;
    const p = this.headMesh.position;
    const cx = p.x + ((bb.min.x + bb.max.x) / 2) * s;
    const cy = p.y + ((bb.min.y + bb.max.y) / 2) * s;
    const frontZ = p.z + bb.max.z * s;
    const headW = (bb.max.x - bb.min.x) * s;

    const planeW = headW * 0.72;
    // 首の部品の角が、チルト約15〜35度で頭の前面から最大 2.2 mm 出る。顔はその前に置く
    this._addFaceMesh(planeW, planeW * H_RATIO, [cx, cy, frontZ], 0.0025);
  }

  _addFaceMesh(width, height, [x, y, z], gap) {
    const mat = new THREE.MeshBasicMaterial({ map: this.faceTexture });
    this.faceMaterial = mat;
    this.setBrightness(this.brightness ?? 1);
    const mesh = new THREE.Mesh(new THREE.PlaneGeometry(width, height), mat);
    // 画面の左右が鏡像にならないよう +z 前面に正対させる
    mesh.position.set(x, y, z + gap);
    this.headGroup.add(mesh);
  }

  _addGlass({ pos, glass }) {
    const h = glass / 2;
    const r = 0.004;
    const outline = new THREE.Shape();
    outline.moveTo(h, h - r);
    outline.absarc(h - r, h - r, r, 0, Math.PI / 2);
    outline.absarc(r - h, h - r, r, Math.PI / 2, Math.PI);
    outline.absarc(r - h, r - h, r, Math.PI, Math.PI * 1.5);
    outline.absarc(h - r, r - h, r, Math.PI * 1.5, Math.PI * 2);
    const mesh = new THREE.Mesh(
      new THREE.ShapeGeometry(outline),
      new THREE.MeshBasicMaterial({ color: 0x050608 })
    );
    mesh.position.set(...pos);
    this.headGroup.add(mesh);
  }

  // 本体の LED。細長い導光部を LED の数に区切って光らせる。
  _addLeds(bars) {
    this.ledBars = bars;
    this.ledMeshes = [];
    this.setLeds(this.leds);
  }

  setLeds(leds) {
    if (leds?.length) this.leds = leds;
    if (!this.ledBars?.length || !leds?.length) return;
    const perBar = leds.length / this.ledBars.length;
    if (!this.ledMeshes.length) {
      leds.forEach((_, i) => {
        const { pos, length } = this.ledBars[Math.floor(i / perBar)];
        const step = length / perBar;
        const mesh = new THREE.Mesh(
          new THREE.BoxGeometry(0.0021, 0.0002, step),
          new THREE.MeshBasicMaterial()
        );
        // 頭の上の角にあり、斜め45度の外側を向く
        mesh.position.set(pos[0], pos[1], pos[2] + length / 2 - ((i % perBar) + 0.5) * step);
        mesh.rotation.z = -Math.sign(pos[0]) * Math.PI / 4;
        this.headGroup.add(mesh);
        this.ledMeshes.push(mesh);
      });
    }
    leds.forEach((rgb, i) => {
      const mesh = this.ledMeshes[i];
      mesh.visible = rgb.some((v) => v > 0);
      mesh.material.color.setRGB(...rgb.map((v) => v / 255), THREE.SRGBColorSpace);
    });
  }

  _loadParts(parts) {
    return Promise.all(parts.map(({ mesh }) => {
      if (!this.geometries.has(mesh)) {
        this.geometries.set(mesh, this.loader.loadAsync(`/meshes/${mesh}`).then((geom) => {
          geom.computeVertexNormals();
          return geom;
        }).catch((e) => {
          this.geometries.delete(mesh); // 次に選んだときに読み直す
          throw e;
        }));
      }
      return this.geometries.get(mesh);
    }));
  }

  _addParts(group, parts, geometries, color) {
    return parts.map((part, i) => {
      const mesh = new THREE.Mesh(geometries[i], this._meshMaterial(color));
      mesh.scale.setScalar(this.model.mesh_scale);
      mesh.position.set(...part.pos);
      mesh.quaternion.copy(quatFromWXYZ(part.quat));
      group.add(mesh);
      return mesh;
    });
  }

  _clearGroup(group) {
    // STL の形状と顔のテクスチャは使い回すので残す
    group.traverse((o) => o.material?.dispose());
    for (let i = group.children.length - 1; i >= 0; i--) {
      group.remove(group.children[i]);
    }
  }

  // 関節角を階層に反映。FK: 固定 body_quat の後に関節軸まわりの回転を合成する。
  // panGroup.quaternion = fixedQuat * axisAngle(axis, panAngle)
  _applyAngles() {
    if (!this._panAxis) return;
    this.panGroup.quaternion
      .copy(this._panFixedQuat)
      .multiply(axisAngleQuat(this._panAxis, this.panAngle));
    this.headGroup.quaternion
      .copy(this._tiltFixedQuat)
      .multiply(axisAngleQuat(this._tiltAxis, this.tiltAngle));
  }

  setAngles(pan, tilt) {
    this.panAngle = pan;
    this.tiltAngle = tilt;
    this._applyAngles();
  }

  setGazeMode(on) {
    this.gazeMode = on;
    if (this.gazeMarker) this.gazeMarker.visible = on;
  }

  setGazeTarget(x, y, z) {
    if (this.gazeMarker) this.gazeMarker.position.set(x, y, z);
  }

  // 画面上の正規化座標 (-1..1) から床面 z=0 のワールド点を返す。なければ null。
  pickGround(ndcX, ndcY) {
    this._raycaster.setFromCamera({ x: ndcX, y: ndcY }, this.camera);
    const pt = new THREE.Vector3();
    const hit = this._raycaster.ray.intersectPlane(this._pickPlane, pt);
    return hit ? pt : null;
  }

  _resize() {
    const w = this.host.clientWidth;
    const h = this.host.clientHeight;
    if (!w || !h) return;
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
    this.renderer.setSize(w, h);
  }

  _animate() {
    this.controls.update();
    if (this.faceTexture) this.faceTexture.needsUpdate = true;
    this.renderer.render(this.scene, this.camera);
    requestAnimationFrame(this._animate);
  }
}
