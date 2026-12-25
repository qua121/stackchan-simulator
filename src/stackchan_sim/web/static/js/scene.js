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

    this.scene.add(new THREE.AxesHelper(0.08));

    // 階層: scene -> baseGroup ; scene -> panGroup -> headGroup
    // pan/head はベース原点 (ワールド原点) を基準にした body_pos を持つため
    // panGroup はシーン直下に置く。中身は build() で組み立てる。
    this.baseGroup = new THREE.Group();
    this.panGroup = new THREE.Group();
    this.headGroup = new THREE.Group();
    this.panGroup.add(this.headGroup);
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

  // /api/model から階層を構築する (起動時に1回だけ呼ぶ)。
  async build(model) {
    this.model = model;
    const { pan, tilt } = model.links;

    await this._addMesh(this.baseGroup, model.base, 0x9fb0c4);

    this._panFixedQuat = quatFromWXYZ(pan.body_quat);
    this.panGroup.position.set(...pan.body_pos);
    await this._addMesh(this.panGroup, pan, 0x6f7d90);

    this._tiltFixedQuat = quatFromWXYZ(tilt.body_quat);
    this.headGroup.position.set(...tilt.body_pos);
    this.headMesh = await this._addMesh(this.headGroup, tilt, 0xc4ccd6);

    this.scene.add(this.panGroup);

    // 注視レイ (頭部ローカル +z = gaze_axis_local)
    this.headGroup.add(new THREE.ArrowHelper(
      new THREE.Vector3(...model.gaze_axis_local).normalize(),
      new THREE.Vector3(0, 0, 0),
      0.18,
      0x38d39f,
      0.03,
      0.02
    ));

    this._applyAngles();
    this.controls.target.set(0, 0, 0.06);
    this.controls.update();
  }

  // 顔(FaceRenderer の canvas)を 3D ヘッドのスクリーン面(+z)に貼り付ける。
  // 組み立て後の実機のように、顔は頭部と一体で pan/tilt に追従する。
  attachFaceCanvas(canvas) {
    this.headMesh.geometry.computeBoundingBox();
    const bb = this.headMesh.geometry.boundingBox;
    const s = this.model.mesh_scale;
    const p = this.headMesh.position;
    const cx = p.x + ((bb.min.x + bb.max.x) / 2) * s;
    const cy = p.y + ((bb.min.y + bb.max.y) / 2) * s;
    const frontZ = p.z + bb.max.z * s;
    const headW = (bb.max.x - bb.min.x) * s;

    const planeW = headW * 0.72;
    const planeH = planeW * H_RATIO;

    const tex = new THREE.CanvasTexture(canvas);
    tex.colorSpace = THREE.SRGBColorSpace;
    const mat = new THREE.MeshBasicMaterial({ map: tex });
    const mesh = new THREE.Mesh(new THREE.PlaneGeometry(planeW, planeH), mat);
    // 画面の左右が鏡像にならないよう +z 前面に正対させる
    mesh.position.set(cx, cy, frontZ + 0.0015);
    this.faceTexture = tex;
    this.headGroup.add(mesh);
  }

  // part ({ mesh, geom_pos }) の STL を読み込み、group に加えて返す。
  async _addMesh(group, part, color) {
    const geom = await this.loader.loadAsync(`/meshes/${part.mesh}`);
    geom.computeVertexNormals();
    const mesh = new THREE.Mesh(geom, this._meshMaterial(color));
    mesh.scale.setScalar(this.model.mesh_scale);
    mesh.position.set(...part.geom_pos);
    group.add(mesh);
    return mesh;
  }

  // 関節角を階層に反映。FK: 固定 body_quat の後に関節軸まわりの回転を合成する。
  // panGroup.quaternion = fixedQuat * axisAngle(axis, panAngle)
  _applyAngles() {
    this.panGroup.quaternion
      .copy(this._panFixedQuat)
      .multiply(axisAngleQuat(this.model.links.pan.joint_axis, this.panAngle));
    this.headGroup.quaternion
      .copy(this._tiltFixedQuat)
      .multiply(axisAngleQuat(this.model.links.tilt.joint_axis, this.tiltAngle));
  }

  setAngles(pan, tilt) {
    this.panAngle = pan;
    this.tiltAngle = tilt;
    this._applyAngles();
  }

  setGazeMode(on) {
    this.gazeMarker.visible = on;
  }

  setGazeTarget(x, y, z) {
    this.gazeMarker.position.set(x, y, z);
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
