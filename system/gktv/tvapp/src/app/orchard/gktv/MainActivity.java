package app.orchard.gktv;

import android.app.Activity;
import android.content.Intent;
import android.os.Build;
import android.os.Bundle;
import android.view.KeyEvent;
import android.view.ViewGroup;
import android.view.WindowManager;
import android.webkit.WebChromeClient;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;

/**
 * 公考错题 · 电视端壳子。
 *
 * 就是个全屏 WebView，直接开工作台里的 /tv 页面；题目、判分、模块筛选全在网页里，
 * 这个 APK 只负责「电视桌面上有个入口，点开就是做题页」。
 *
 * 两个刻意的设计：
 *  1) **不拦截方向键**。壳子一旦拦截 D-pad，页面就收不到 keydown（隔壁 app.orchard.tvweb
 *     就是这么干的，只能靠注入 __tvnav 兜），而我们的页面自己实现了顺序导航，直接放行最省事。
 *  2) 支持 VIEW 意图（带 http data），这样 adb 的 `am start -a VIEW -d <url>` 能直接换地址。
 */
public class MainActivity extends Activity {

    /** 默认地址：走 80 端口的短地址，服务端认电视 UA 会跳到 /tv?k=…（token 由服务端下发，不硬编码）。 */
    private static final String DEFAULT_URL = "http://192.168.0.159/";

    private WebView web;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        // 做题时别让屏幕自己熄掉（比去改系统锁屏设置更可靠）
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);

        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(0xFF0B0F16);

        web = new WebView(this);
        web.setBackgroundColor(0xFF0B0F16);
        web.setFocusable(true);
        web.setFocusableInTouchMode(true);

        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setLoadWithOverviewMode(true);
        s.setUseWideViewPort(true);
        s.setSupportZoom(false);
        s.setBuiltInZoomControls(false);
        s.setMediaPlaybackRequiresUserGesture(false);
        if (Build.VERSION.SDK_INT >= 21) {
            s.setMixedContentMode(WebSettings.MIXED_CONTENT_ALWAYS_ALLOW);
        }
        // 打个标记：服务端靠 UA 判断"这是电视"，短地址才能跳 /tv 而不是 /admin。
        // 光靠 "Android" 不行（WebView 的 UA 含 Mobile，会被判成手机）。
        s.setUserAgentString(s.getUserAgentString() + " gktv-tvapp");

        web.setWebChromeClient(new WebChromeClient());
        web.setWebViewClient(new WebViewClient());

        root.addView(web, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        setContentView(root);

        web.loadUrl(urlFrom(getIntent()));
        web.requestFocus();
    }

    /** 有 VIEW data 就用它，没有就用默认短地址。 */
    private String urlFrom(Intent intent) {
        if (intent != null) {
            String data = intent.getDataString();
            if (data != null && data.startsWith("http")) return data;
        }
        return DEFAULT_URL;
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        if (intent != null && intent.getDataString() != null && web != null) {
            web.loadUrl(intent.getDataString());
        }
    }

    @Override
    public boolean onKeyDown(int keyCode, KeyEvent event) {
        // 返回键：网页里有历史就后退，没有就正常退出回桌面（别把用户困在应用里）
        if (keyCode == KeyEvent.KEYCODE_BACK && web != null && web.canGoBack()) {
            web.goBack();
            return true;
        }
        return super.onKeyDown(keyCode, event);
    }

    @Override
    protected void onPause() {
        super.onPause();
        if (web != null) web.onPause();
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (web != null) web.onResume();
    }

    @Override
    protected void onDestroy() {
        if (web != null) {
            web.loadUrl("about:blank");
            web.destroy();
            web = null;
        }
        super.onDestroy();
    }
}
