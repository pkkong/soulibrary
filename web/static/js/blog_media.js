// Tap-to-play for official trailers in blog posts: the YouTube player loads only on tap.
(function () {
    document.addEventListener("click", function (event) {
        var button = event.target.closest && event.target.closest(".blog-video-play");
        if (!button) return;
        var id = button.getAttribute("data-youtube-id") || "";
        if (!/^[A-Za-z0-9_-]{11}$/.test(id)) return;
        var frame = document.createElement("iframe");
        frame.src = "https://www.youtube-nocookie.com/embed/" + id + "?autoplay=1&rel=0";
        frame.title = button.getAttribute("aria-label") || "YouTube 영상";
        frame.allow = "autoplay; encrypted-media; picture-in-picture";
        frame.allowFullscreen = true;
        frame.className = "blog-video-frame";
        button.replaceWith(frame);
    });
})();
