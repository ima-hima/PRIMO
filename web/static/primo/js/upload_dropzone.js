// Let people drag a CSV onto the upload pages instead of using the file picker.
// The normal file input still works; this only adds a drop target around it.
document.addEventListener("DOMContentLoaded", function () {
  var inputs = document.querySelectorAll('form input[type="file"]');

  // A file dropped outside a drop zone would otherwise open in the browser
  // and throw away the page.
  ["dragover", "drop"].forEach(function (name) {
    window.addEventListener(name, function (e) {
      e.preventDefault();
    });
  });

  inputs.forEach(function (input) {
    var zone = document.createElement("div");
    zone.className = "dropzone";
    var hint = document.createElement("span");
    hint.className = "dropzone-hint";
    var status = document.createElement("div");
    status.className = "dropzone-status";

    input.parentNode.insertBefore(zone, input);
    zone.appendChild(hint);
    zone.appendChild(input);
    zone.appendChild(status);
    hint.textContent = "Drag a CSV file here, or choose one: ";

    function showName() {
      status.classList.remove("dropzone-error");
      status.textContent =
        input.files.length > 0 ? "Selected: " + input.files[0].name : "";
    }

    zone.addEventListener("dragenter", function () {
      zone.classList.add("dropzone-active");
    });
    zone.addEventListener("dragleave", function (e) {
      if (!zone.contains(e.relatedTarget)) {
        zone.classList.remove("dropzone-active");
      }
    });
    zone.addEventListener("drop", function (e) {
      zone.classList.remove("dropzone-active");
      var files = e.dataTransfer.files;
      if (files.length !== 1) {
        status.textContent = "Please drop a single CSV file.";
        status.classList.add("dropzone-error");
        return;
      }
      if (!/\.csv$/i.test(files[0].name)) {
        status.textContent = files[0].name + " is not a .csv file.";
        status.classList.add("dropzone-error");
        return;
      }
      input.files = files;
      showName();
    });
    input.addEventListener("change", showName);
  });
});
