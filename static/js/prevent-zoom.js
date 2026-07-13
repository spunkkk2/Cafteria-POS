(function () {
    var blockGesture = function (event) {
        event.preventDefault();
    };

    document.addEventListener("gesturestart", blockGesture, { passive: false });
    document.addEventListener("gesturechange", blockGesture, { passive: false });
    document.addEventListener("gestureend", blockGesture, { passive: false });

    document.addEventListener("wheel", function (event) {
        if (event.ctrlKey) {
            event.preventDefault();
        }
    }, { passive: false });

    document.addEventListener("keydown", function (event) {
        if (!event.ctrlKey) {
            return;
        }

        if (
            event.key === "+"
            || event.key === "-"
            || event.key === "="
            || event.key === "0"
        ) {
            event.preventDefault();
        }
    });
})();
