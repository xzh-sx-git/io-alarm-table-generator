# IO／报警表生成器

一个免费的 Windows 桌面工具，用于分析项目中的 IO 和报警头文件，生成表格并检查定义冲突。

[下载最新版本](https://github.com/xzh-sx-git/io-alarm-table-generator/releases/latest)

## 功能

- 分析 IO 输入、输出定义与报警错误码。
- 生成便于核对的 IO 表与报警表。
- 检查重复、缺失和定义冲突。
- 支持拖放文件与结果一致性校验。

详细说明见 [说明.md](说明.md)。

## 下载与使用

1. 打开 [最新 Release](https://github.com/xzh-sx-git/io-alarm-table-generator/releases/latest)。
2. 下载名称以 `io-alarm-table-generator-` 开头的 Windows EXE。
3. 按界面提示选择项目定义文件并生成表格。

程序无需登录、授权文件或联网。首次运行可能出现 Windows SmartScreen 提示，可核对 Release 中提供的 SHA-256。

## 从源码运行

需要 Windows 和 Python 3.9 及以上版本。

```powershell
python -m pip install -r requirements.txt
python main.py
```

## 构建 EXE

```powershell
python -m pip install -r requirements-build.txt
python build_exe.py
```

输出位于 `dist/`，该目录不会提交到 Git。

## 开源与隐私

- 本项目采用 [Apache License 2.0](LICENSE)。
- 所有解析都在本机完成。
- 程序不包含授权锁、账号、广告、遥测或网络请求。

## 参与贡献

`pro1`～`pro4` 等具体项目文件没有进入公开仓库。提交测试数据和 issue 时，请使用去除客户名称、路径和业务定义的示例。
