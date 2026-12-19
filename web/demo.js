"use strict";

// Synthetic values only. Reserved documentation addresses never reach SSH.
function examples() {
  const configs = [
    ["训练节点 01", "192.0.2.11", "NPU", "Ascend 950DT", 96, [71, 69, 72, 68, 5, 5, 4, 5]],
    ["推理集群 02", "192.0.2.12", "GPU", "NVIDIA H100", 80, [88, 91, 85, 90, 54, 56, 55, 52, 24, 38, 30, 26, 0, 0, 0, 0]],
    ["训练节点 03", "192.0.2.13", "GPU", "NVIDIA A100", 80, [42, 49, 59, 62, 70, 78, 85, 92]],
    ["开发节点 01", "192.0.2.14", "NPU", "Ascend 910B", 64, [5, 5, 5, 5, 12, 22, 33, 34]],
    ["渲染节点 01", "192.0.2.15", "GPU", "NVIDIA L40S", 48, [81, 68, 21, 0]],
  ];
  return configs.map(([name, host, kind, model, size, loads], index) => {
    const tasks = [], jobs = [];
    const cards = loads.map((pct, i) => {
      const id = kind + " " + i;
      const used = Math.round(size * 1024 * pct / 100);
      if (pct > 5) {
        const pid = 28410 + 100 * index + i;
        const cwd = i % 2 ? "/home/research/image-model" : "/workspace/vision";
        jobs.push({pid, device: id, used: used - 240});
        tasks.push({pid, kind: i % 2 ? "宿主机" : "Docker", user: i % 2 ? "research" : "root",
          name: i % 2 ? null : "vision-worker-" + i, inner: i % 2 ? null : 120 + i,
          cwd, pwd: cwd, exe: "/opt/env/bin/python",
          command: "/opt/env/bin/python -u train.py --config configs/large.yaml --batch-size 32 --local-rank " + i + " --output-dir './runs/experiment 01'",
          parent: {pid: pid - 30, cwd, command: "torchrun --nproc-per-node=4 train.py --config configs/large.yaml --batch-size 32 --output-dir './runs/experiment 01'"}});
      }
      return {id, model, used, total: size * 1024};
    });
    return {name, host, port: 22, id: "demo" + index, user: "demo", data: {cards, tasks, jobs, warnings: [], time: Date.now()}};
  });
}
