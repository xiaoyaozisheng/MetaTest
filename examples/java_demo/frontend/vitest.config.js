// 零依赖配置：不 import "vitest/config"——本项目按设计不装本地 node_modules
//（全局 vitest + 沙箱排除 node_modules），纯对象导出走 vite 默认加载即可。
export default {
  test: {
    // 只认 tests/ 下的用例：src/ 是变异对象，混进测试会让分数虚高
    include: ["tests/**/*.spec.js"],
    environment: "node",
  },
};
