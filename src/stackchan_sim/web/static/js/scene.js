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

  // /api/model から階層を構築する。
  async build(model, meshBase = '/meshes/') {
    this.model = model;
    const s = model.mesh_scale;

    // 既存メッシュをクリア (サーボ/構成変更で再構築されうる)
    this._clearGroup(this.baseGroup);
    this.scene.remove(this.panGroup);
    this.panGroup = new THREE.Group();
    this.headGroup = new THREE.Group();

    // --- base ---
    const baseMesh = await this._loadMesh(meshBase + model.base.mesh, 0x9fb0c4, s);
    baseMesh.position.set(...model.base.geom_pos);
    this.baseGroup.add(baseMesh);

    // --- pan ---
    const pan = model.links.pan;
    this._panFixedQuat = quatFromWXYZ(pan.body_quat);
    this._panAxis = pan.joint_axis;
    this.panGroup.position.set(...pan.body_pos);
    const panMesh = await this._loadMesh(meshBase + pan.mesh, 0x6f7d90, s);
    panMesh.position.set(...pan.geom_pos);
    this.panGroup.add(panMesh);

    // --- tilt / head ---
    const tilt = model.links.tilt;
    this._tiltFixedQuat = quatFromWXYZ(tilt.body_quat);
    this._tiltAxis = tilt.joint_axis;
    this.headGroup.position.set(...tilt.body_pos);
    const headMesh = await this._loadMesh(meshBase + tilt.mesh, 0xc4ccd6, s);
    headMesh.position.set(...tilt.geom_pos);
    this.headGroup.add(headMesh);
    this.headMesh = headMesh;

    // 階層: scene -> baseGroup ; scene -> panGroup -> headGroup
    // pan/head はベース原点 (ワールド原点) を基準にした body_pos を持つため
    // panGroup はシーン直下に置く。
    this.panGroup.add(this.headGroup);
    this.scene.add(this.panGroup);

    // 注視レイ (頭部ローカル +z = gaze_axis_local)
    this._gazeAxisLocal = new THREE.Vector3(...model.gaze_axis_local).normalize();
    if (this.gazeArrow) this.headGroup.remove(this.gazeArrow);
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
    if (!this.headMesh) return;
    this.headMesh.geometry.computeBoundingBox();
    const bb = this.headMesh.geometry.boundingBox;
    const s = this.model.mesh_scale;
    const p = this.headMesh.position;
    const cx = p.x + ((bb.min.x + bb.max.x) / 2) * s;
    const cy = p.y + ((bb.min.y + bb.max.y) / 2) * s;
    const frontZ = p.z + bb.max.z * s;
    const headW = (bb.max.x - bb.min.x) * s;

    const planeW = headW * 0.72;
    const planeH = planeW * (H_RATIO);

    const tex = new THREE.CanvasTexture(canvas);
    tex.colorSpace = THREE.SRGBColorSpace;
    const mat = new THREE.MeshBasicMaterial({ map: tex });
    const mesh = new THREE.Mesh(new THREE.PlaneGeometry(planeW, planeH), mat);
    // 画面の左右が鏡像にならないよう +z 前面に正対させる
    mesh.position.set(cx, cy, frontZ + 0.0015);
    if (this.faceMesh) this.headGroup.remove(this.faceMesh);
    this.faceMesh = mesh;
    this.faceTexture = tex;
    this.headGroup.add(mesh);
  }

  async _loadMesh(url, color, scale) {
    const geom = await new Promise((resolve, reject) => {
      this.loader.load(url, resolve, undefined, reject);
    });
    geom.computeVertexNormals();
    const mesh = new THREE.Mesh(geom, this._meshMaterial(color));
    mesh.scale.set(scale, scale, scale);
    return mesh;
  }

  _clearGroup(group) {
    for (let i = group.children.length - 1; i >= 0; i--) {
      group.remove(group.children[i]);
    }
  }

  // 関節角を階層に反映。FK: 固定 body_quat の後に関節軸まわりの回転を合成する。
  // panGroup.quaternion = fixedQuat * axisAngle(axis, panAngle)
  _applyAngles() {
    if (!this.model) return;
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
