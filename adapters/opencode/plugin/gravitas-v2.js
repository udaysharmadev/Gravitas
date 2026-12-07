import { createV2Hooks } from "./gravitas-core.mjs";

export default {
  id: "gravitas",
  async setup(ctx) {
    const directory = ctx?.location?.directory;
    if (typeof directory !== "string" || !directory) {
      throw new Error("[gravitas] OpenCode V2 location directory unavailable");
    }
    if (typeof ctx?.tool?.hook !== "function") {
      throw new Error("[gravitas] OpenCode V2 tool hook API unavailable");
    }
    const hooks = createV2Hooks(directory);
    await ctx.tool.hook("execute.before", hooks.before);
    await ctx.tool.hook("execute.after", hooks.after);
  },
};
