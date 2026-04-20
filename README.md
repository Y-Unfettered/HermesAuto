# HermesAuto

[![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11-0078D4)](./README.md)
[![Python](https://img.shields.io/badge/Python-3.13%2B-3776AB)](./README.md)
[![License](https://img.shields.io/badge/License-MIT-green.svg)](./LICENSE)
[![Status](https://img.shields.io/badge/Status-V1.0-111111)](./README.md)

`HermesAuto` 是一个面向普通 Windows 用户的 `Hermes Agent` 一键安装工具。

它的目标很直接：尽量把 `WSL2 + Ubuntu + Hermes Agent + 模型预配置` 这条原本偏开发者的安装链路，封装成一个完全不懂代码的朋友也能直接双击使用的中文 GUI 工具。

项目免费开源，采用 `MIT License`。

## 项目定位

- 给不熟悉命令行的朋友提供一个可直接使用的安装工具
- 给内容创作者提供一个可交付、可演示、可复用的 AI 工具安装器项目模板
- 作为后续开发同类 Windows 一键安装工具的参考样板

## 当前功能

- 检测 Windows 侧 `WSL`、目标 Linux 发行版、WSL 内 `Git`、`Hermes`、配置文件状态
- 优先使用本地离线包安装或升级 WSL 运行时
- 优先使用本地离线 `.wsl` 包导入 `Ubuntu`
- 在 WSL 内补齐 Hermes 安装所需基础依赖
- 按 Hermes 官方路线安装 `Hermes Agent`
- 自动写入 `~/.hermes/config.yaml` 和 `~/.hermes/.env`
- 支持 `OpenRouter` 和 `自定义 OpenAI 兼容接口`
- 提供 `消息渠道` 页，支持飞书 / 微信入口
- 提供 `打开 Hermes 终端 / 启动 Gateway / hermes doctor / hermes status / 打开配置目录`
- 提供浅色 / 深色模式和中文化界面

## 技术路线

这个工具不是在 Windows 原生环境里直接装 Hermes。

当前实现遵循 Hermes 官方文档推荐路线：

1. 在 Windows 侧安装或升级 `WSL2`
2. 安装或导入 `Ubuntu`
3. 进入 WSL 内安装 Hermes
4. 预写模型配置
5. 再提供日常使用和消息渠道入口

这意味着：

- 目标机器需要支持 `WSL2`
- Hermes 实际运行在 `WSL` 内，不是 Windows 原生进程
- 首次启用 WSL 的机器，可能仍会遇到重启或首次初始化等待

## 离线资源

当前工具优先读取项目根目录下的离线包：

- `wsl*.msi`
- `*.wsl`

例如：

- `wsl.2.6.3.0.x64.msi`
- `ubuntu-24.04.4-wsl-amd64.wsl`

这些文件在本地开发和打包时使用，但默认**不会提交到 Git 仓库**，避免仓库体积过大，也避免把二进制安装包直接塞进源码仓库。

## 本地开发

环境要求：

- Windows
- Python 3.13+
- PyInstaller

常用命令：

```powershell
python -m py_compile .\main.py
.\build.ps1
```

打包输出：

```text
release/HermesSetupTool/
  HermesSetupTool.exe
  installer-config.template.json
  payload/
    README.txt
```

如果项目根目录存在离线安装包，构建脚本会一起复制到 `release/HermesSetupTool/`。

## 仓库结构

```text
HermesAuto/
  main.py
  build.ps1
  HermesSetupTool.spec
  installer-config.template.json
  payload/
    README.txt
  README.md
  LICENSE
```

## 适用场景

- 想把 Hermes Agent 做成“发给朋友直接用”的安装器
- 想研究 Windows GUI 工具如何封装 `WSL + Linux CLI`
- 想沉淀一套适合 AI 工具分发的中文安装器模板

## 不放进仓库的内容

默认不提交以下内容：

- PyInstaller 构建缓存
- `release` 打包产物
- 本地保存的 `installer-config.json`
- 离线 `WSL / Ubuntu` 安装包

如果你要对外分发成品，建议走：

- GitHub 仓库放源码
- GitHub Release 或网盘分发 `.exe + 离线包`

## 开源协议

本项目采用 [MIT License](./LICENSE)。

你可以自由使用、修改、分发，但请自行评估 Hermes 官方项目、第三方模型服务、以及离线安装包的各自许可和分发要求。
