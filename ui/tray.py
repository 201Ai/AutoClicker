"""Marshal tray callbacks to Tk via the application's queue."""
import threading
import pystray
from PIL import Image
from ui.appearance import ICON


class Tray:
    def __init__(self, events):
        def send(action):
            def callback(icon, item):
                events.put(("tray", action, 0))
            return callback

        items = [pystray.MenuItem("显示窗口", send("show"), default=True)]
        items.append(pystray.MenuItem("退出程序", send("quit")))
        with Image.open(ICON) as image:
            bitmap = image.copy()
        self.closed = False
        self.icon = pystray.Icon("AutoClicker", bitmap, "连点器", pystray.Menu(*items))
        self.ready = False

        def setup(icon):
            icon.visible = True
            self.ready = True
            if self.closed:
                icon.stop()
            else:
                events.put(("tray", "ready", 0))

        threading.Thread(target=self.icon.run, args=(setup,), daemon=True).start()

    def close(self):
        self.closed = True
        if self.ready:
            self.icon.stop()
