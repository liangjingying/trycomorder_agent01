import { mkdir, readdir, rm } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

const setupDir = path.dirname(fileURLToPath(import.meta.url));

export default async function globalSetup() {
  const e2eRoot = path.resolve(setupDir, "../../backend/.e2e");
  await mkdir(e2eRoot, { recursive: true });

  // 每次运行使用独立 run-* 目录，不删除仍在使用的数据库；
  // 仅尽力清理 1 小时前的历史目录，失败（如文件被占用）直接跳过。
  const cutoff = Date.now() - 60 * 60 * 1000;
  let entries: string[] = [];
  try {
    entries = await readdir(e2eRoot);
  } catch {
    return;
  }
  await Promise.all(
    entries
      .filter((entry) => entry.startsWith("run-"))
      .map(async (entry) => {
        const target = path.join(e2eRoot, entry);
        try {
          const { stat } = await import("node:fs/promises");
          const info = await stat(target);
          if (info.mtimeMs < cutoff) {
            await rm(target, { recursive: true, force: true });
          }
        } catch {
          // 忽略清理失败，不影响本次运行。
        }
      }),
  );
}
