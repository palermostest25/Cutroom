const { contextBridge } = require("electron");

contextBridge.exposeInMainWorld("cutroomDesktop", {
  isDesktop: true,
  platform: process.platform,
});
