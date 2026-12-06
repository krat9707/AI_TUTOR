gsap.registerPlugin(ScrollTrigger);

const canvas = document.getElementById("webgl-bg");
const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true });
renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
renderer.setSize(window.innerWidth, window.innerHeight);
renderer.setClearColor(0x000000, 0);

const scene = new THREE.Scene();
const camera = new THREE.PerspectiveCamera(75, window.innerWidth / window.innerHeight, 0.1, 2500);
camera.position.z = 600;

const PARTICLE_COUNT = window.innerWidth < 768 ? 12000 : 30000;
const positions = new Float32Array(PARTICLE_COUNT * 3);
for (let i = 0; i < PARTICLE_COUNT; i++) {
  const r = 1000 + Math.random() * 500;
  const theta = Math.random() * Math.PI * 2;
  const phi = Math.acos(Math.random() * 2 - 1);
  positions[i * 3]     = r * Math.sin(phi) * Math.cos(theta);
  positions[i * 3 + 1] = r * Math.sin(phi) * Math.sin(theta);
  positions[i * 3 + 2] = (Math.random() - 0.5) * 2000;
}
const particleGeo = new THREE.BufferGeometry();
particleGeo.setAttribute("position", new THREE.BufferAttribute(positions, 3));

function makeCircleTexture() {
  const size = 64;
  const cv = document.createElement("canvas");
  cv.width = cv.height = size;
  const ctx = cv.getContext("2d");
  const half = size / 2;
  const grad = ctx.createRadialGradient(half, half, 0, half, half, half);
  grad.addColorStop(0,   "rgba(255,255,255,1)");
  grad.addColorStop(0.4, "rgba(255,255,255,0.8)");
  grad.addColorStop(1,   "rgba(255,255,255,0)");
  ctx.fillStyle = grad;
  ctx.beginPath();
  ctx.arc(half, half, half, 0, Math.PI * 2);
  ctx.fill();
  return new THREE.CanvasTexture(cv);
}

const particleMat = new THREE.PointsMaterial({
  size: 8, map: makeCircleTexture(), color: 0x000000,
  transparent: true, opacity: 0.22, sizeAttenuation: true,
  depthWrite: false, alphaTest: 0.01
});
const particles = new THREE.Points(particleGeo, particleMat);
scene.add(particles);

const clusters = [];
const clusterMats = [];

function addStarSphere(x, y, z, radius, starCount) {
  const pts = new Float32Array(starCount * 3);
  for (let i = 0; i < starCount; i++) {
    const theta = Math.random() * Math.PI * 2;
    const phi = Math.acos(2 * Math.random() - 1);
    const r = radius + (Math.random() - 0.5) * radius * 0.08;
    pts[i * 3]     = r * Math.sin(phi) * Math.cos(theta);
    pts[i * 3 + 1] = r * Math.sin(phi) * Math.sin(theta);
    pts[i * 3 + 2] = r * Math.cos(phi);
  }
  const geo = new THREE.BufferGeometry();
  geo.setAttribute("position", new THREE.BufferAttribute(pts, 3));
  const mat = new THREE.PointsMaterial({
    size: 2.8, color: 0x000000, transparent: true, opacity: 0.25, sizeAttenuation: true
  });
  const mesh = new THREE.Points(geo, mat);
  mesh.position.set(x, y, z);
  scene.add(mesh);
  clusters.push(mesh);
  clusterMats.push(mat);
}

addStarSphere(300, 100, 100, 140, 2200);
addStarSphere(-400, -200, -300, 180, 3200);
addStarSphere(0, -600, -100, 240, 5000);

window.updateParticleTheme = function(theme) {
  const targetColor = theme === 'dark' ? new THREE.Color(0xffffff) : new THREE.Color(0x000000);
  const targetOpacity = theme === 'dark' ? 0.15 : 0.22;
  const clusterOpacity = theme === 'dark' ? 0.30 : 0.25;
  gsap.to(particleMat.color, { r: targetColor.r, g: targetColor.g, b: targetColor.b, duration: 1, ease: "power2.inOut" });
  gsap.to(particleMat, { opacity: targetOpacity, duration: 1, ease: "power2.inOut" });
  clusterMats.forEach(mat => {
    gsap.to(mat.color, { r: targetColor.r, g: targetColor.g, b: targetColor.b, duration: 1, ease: "power2.inOut" });
    gsap.to(mat, { opacity: clusterOpacity, duration: 1, ease: "power2.inOut" });
  });
};

// Apply initial theme
if (document.documentElement.classList.contains('dark')) {
  particleMat.color.set(0xffffff); particleMat.opacity = 0.15;
  clusterMats.forEach(mat => { mat.color.set(0xffffff); mat.opacity = 0.30; });
}

// Scroll animations
const scrollConfig = { trigger: "body", start: "top top", end: "bottom bottom", scrub: true };
gsap.to(camera.position, { y: -1200, z: 200, ease: "none", scrollTrigger: { ...scrollConfig, scrub: 1.5 } });
gsap.to(particles.rotation, { y: Math.PI * 0.4, x: Math.PI * 0.2, ease: "none", scrollTrigger: { ...scrollConfig, scrub: 2 } });

window.addEventListener("resize", () => {
  camera.aspect = window.innerWidth / window.innerHeight;
  camera.updateProjectionMatrix();
  renderer.setSize(window.innerWidth, window.innerHeight);
});

const clock = new THREE.Clock();
(function animate() {
  requestAnimationFrame(animate);
  const t = clock.getElapsedTime();
  particles.rotation.z += 0.00015;
  particles.rotation.y += 0.00005;
  clusters.forEach((c, i) => {
    c.rotation.y += 0.0008 * (i + 1);
    c.rotation.x += 0.0004 * (i + 1);
  });
  const tx = Math.sin(t * 0.15) * 90;
  const ty = Math.cos(t * 0.12) * 70;
  const tz = Math.sin(t * 0.08) * 50;
  camera.position.x += (tx - camera.position.x) * 0.02;
  camera.position.y += (ty - camera.position.y) * 0.02;
  camera.position.z += (600 + tz - camera.position.z) * 0.02;
  renderer.render(scene, camera);
})();
