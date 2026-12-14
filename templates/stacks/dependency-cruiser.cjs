/** @type {import('dependency-cruiser').IConfiguration} */
module.exports = {
  forbidden: [
    {
      name: "no-circular",
      severity: "error",
      comment: "禁止模块间循环依赖，请抽取共享类型或纯逻辑到独立底层模块。",
      from: {},
      to: {
        circular: true,
      },
    },
    {
      name: "no-lib-to-ui",
      severity: "error",
      comment: "底层 lib/ 纯逻辑禁止反向依赖上层 UI 组件或页面。",
      from: {
        path: "^(?:src/)?lib/",
      },
      to: {
        path: "^(?:src/)?(?:app|pages|components|features)/",
      },
    },
    {
      name: "no-shared-to-feature",
      severity: "error",
      comment: "共享组件 shared/ 禁止依赖具体业务域模块。",
      from: {
        path: "^(?:src/)?(?:app/)?features/shared/",
      },
      to: {
        path: "^(?:src/)?(?:app/)?features/(?!shared/)",
      },
    },
  ],
  options: {
    doNotFollow: {
      path: "node_modules",
    },
    tsPreCompilationDeps: true,
    combinedDependencies: true,
    tsConfig: {
      fileName: "tsconfig.json",
    },
  },
};
