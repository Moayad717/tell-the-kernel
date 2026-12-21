# Raspberry Pi 4: step by step

The plan, prediction rule and pass/fail rules are in `plan.md`. This file is only the procedure.
Total time: about 1 hour of setup, then 1 to 3 hours of runs (depends on the drive).

## 0. What is already prepared on the laptop
- OS image: `~/pi-image/2026-12-11-raspios-trixie-arm64-lite.img.xz` (Raspberry Pi OS Lite 64-bit, checked against its SHA-256).
- Bundle: `~/pi-bundle.tar.gz` (scripts, the llama.cpp patch and commit, pin lists, the laptop's reads per token). Rebuild it any time with `./experiments/pi4-evaluation/make_bundle.sh`.

## 1. Write the card (laptop)
Use Raspberry Pi Imager. It sets the user, SSH and Wi-Fi for you:
```
sudo apt install rpi-imager
rpi-imager
```
Choose Raspberry Pi 4, then "Use custom" and select the `.img.xz` above. Then choose the SD card or the USB SSD.
In the settings (gear icon): hostname `pi4`, a user and password, Wi-Fi if no cable, **enable SSH**.

A USB 3 SSD is better than an SD card: an SD card reads about 40 to 90 MB/s and makes the capped runs very slow. Either works, because the run script picks the number of tokens from the measured drive speed. Write down which one you used.

## 2. First boot and copy (laptop)
```
ping pi4.local                      # wait until it answers, about a minute
scp ~/pi-bundle.tar.gz USER@pi4.local:
ssh USER@pi4.local mkdir -p models
scp ~/models/tinyllama-1.1b-chat-v1.0.Q4_K_M.gguf ~/models/Qwen3-1.7B-Q4_K_M.gguf ~/models/Qwen3-4B-Q4_K_M.gguf USER@pi4.local:models/
```
On a 2 GB Pi skip Qwen3-4B (copy only the first two).

## 3. Setup (on the Pi, over ssh)
```
ssh USER@pi4.local
tar xzf pi-bundle.tar.gz && cd pi-bundle
./setup_pi.sh          # asks for the password once, builds llama.cpp (about 15 to 25 minutes)
sudo reboot
```

## 4. Measure, predict, commit (on the Pi, then the laptop)
```
ssh USER@pi4.local
cd pi-bundle
./run_pi.sh check      # must end with "check passed"
./run_pi.sh drive      # drive speed on each cold model file
./run_pi.sh fast       # uncapped speed of each model
./run_pi.sh predict    # prints the predictions table
```
Copy the printed table into the "Predictions" section of `experiments/pi4-evaluation/plan.md` on the laptop, with the date, and **commit and push it before step 5**. That is what makes the predictions honest.

## 5. Run (on the Pi)
```
nohup ./run_pi.sh run > run.log 2>&1 &   # keeps going if ssh drops. Watch: tail -f run.log
./run_pi.sh summary                       # after it finishes: measured against predicted
```
It is resumable: if it stops, run the same command again.

## 6. Bring the results back (laptop)
```
scp -r USER@pi4.local:pi-bundle/results USER@pi4.local:pi-bundle/data experiments/pi4-evaluation/
```
Then fill the Results table in `plan.md`, set `\pitrue` in both paper files, and fill `tab:pi`.
