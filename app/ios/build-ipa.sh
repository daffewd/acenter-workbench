#!/usr/bin/env bash
# 在 macOS 上生成未签名 .ipa（Windows 无法编译 iOS 二进制，必须在 macOS / 云 macOS 上跑）。
#
#   bash build-ipa.sh
#
# 产物：app/ios/build/Workbench.ipa
# 安装：Windows 上可用 Sideloadly / AltStore，配合自己的 Apple ID 自签后装到 iPhone。
set -euo pipefail
cd "$(dirname "$0")"

command -v xcodebuild >/dev/null 2>&1 || {
  echo "需要 macOS + Xcode：当前系统没有 xcodebuild。" >&2
  exit 1
}

echo "==> 同步 Web 资源"
npm install --no-audit --no-fund
npx cap sync ios

echo "==> 编译（未签名）"
rm -rf build
xcodebuild \
  -project ios/App/App.xcodeproj \
  -scheme App \
  -configuration Release \
  -destination 'generic/platform=iOS' \
  -derivedDataPath build/DerivedData \
  CODE_SIGNING_ALLOWED=NO \
  CODE_SIGNING_REQUIRED=NO \
  CODE_SIGN_IDENTITY="" \
  ARCHS=arm64 \
  clean build

APP="build/DerivedData/Build/Products/Release-iphoneos/App.app"
[ -d "$APP" ] || { echo "没有找到编译产物：$APP" >&2; exit 1; }

echo "==> 打包 Payload"
mkdir -p build/Payload
cp -R "$APP" build/Payload/
(cd build && zip -qry Workbench.ipa Payload)

ls -lh build/Workbench.ipa
echo
echo "完成：$(pwd)/build/Workbench.ipa"
echo "用 Sideloadly 打开该文件，登录自己的 Apple ID 签名后安装到 iPhone。"
