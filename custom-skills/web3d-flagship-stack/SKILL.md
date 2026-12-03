---
name: web3d-flagship-stack
description: 现代多文件 3D 与 WebGL 旗舰工程规范：React + TypeScript + Vite + Three.js/R3F/Drei + PBR/HDRI/离线 Draco + IndexedDB 本地持久化。
---
# 现代多文件 3D / WebGL 工程规范

1. **工程底座**：默认使用 React + TypeScript + Vite + Three.js（或 React Three Fiber + Drei；若场景更契合则统一采用 Babylon.js），拒绝把复杂 3D 应用硬塞进单文件 HTML。
2. **离线可用资产**：GLTF/GLB 支持 Draco 压缩时，务必将 `draco_decoder.wasm` 等解码器打包至 `public/draco/` 本地加载；内置程序化 HDRI 环境光兜底，同时支持拖入真实 `.hdr`。
3. **持久化与导出**：模型/配置/视角状态用 IndexedDB（如 `idb-keyval`）本地保存，支持导出 PNG、GLB 与可重新导入的场景 JSON。
4. **交付验收**：必须通过 `tsc` + `npm run build` + `autopilot see dist/` 双视口（1280×800 与 390×844）无头视觉检查。
