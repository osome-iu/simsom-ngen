# SimSoM NGen Quick Start

This guide shows you how to run the SimSoM NGen web interface on macOS or Windows. You will set up Docker Desktop, download the project, and run your first simulation.

## 1. Install and start Docker Desktop

If Docker Desktop is already installed, skip steps 1 and 2 below and continue with step 3 to open Docker Desktop.

1. Download Docker Desktop for your computer:
   - [Docker Desktop for Mac](https://docs.docker.com/desktop/setup/install/mac-install/)
   - [Docker Desktop for Windows](https://docs.docker.com/desktop/setup/install/windows-install/)

   **Tip for Mac:** Choose the download for Apple silicon or Intel. To check which you have, open the Apple menu () and select **About This Mac**.

2. Open the downloaded installer and follow the instructions. Restart your computer if prompted.

   On Windows, Docker may ask you to enable or update WSL 2 and restart. See the Windows installation link above if you need help with those steps.

3. Open **Docker Desktop** and wait until it says the engine is running. Signing in to Docker Desktop is not required. Keep Docker Desktop open while using SimSoM.

## 2. Download SimSoM NGen

1. Open the [SimSoM NGen development branch](https://github.com/osome-iu/simsom-ngen/tree/dev).
2. Above the list of files, select the green **Code** button. In the menu that opens, select **Download ZIP**.
3. Find the ZIP file in your Downloads folder and extract it:
   - **Mac:** Double-click the ZIP file.
   - **Windows:** Right-click the ZIP file, select **Extract All**, and follow the prompts.
4. Open the extracted folder. You should see a file called `compose.yaml`.

## 3. Start the interface

First, open a terminal in the folder containing `compose.yaml`:

- **Mac:** In Finder, right-click the extracted `simsom-ngen-dev` folder and select **New Terminal at Folder**. It may be under **Services** in the menu.
- **Windows:** In File Explorer, open the extracted SimSoM folder. Click the address bar, type `powershell`, and press **Enter**.

Copy and paste this command into the terminal and press **Return** or **Enter**:

```sh
docker compose --profile gui up --build dashboard
```

**macOS:** If a message says “Docker” would like to access files in your Downloads folder, select **Allow**.

The first start downloads and builds the software, so it may take several minutes. Later starts are usually faster because Docker reuses previously built images.

You will see messages in the terminal as the application starts. When the interface is ready, you will see:

```text
************************************************
SimSoM NGen is ready!
Open http://127.0.0.1:5173 in your browser.
************************************************
```

Open [http://127.0.0.1:5173](http://127.0.0.1:5173) in your browser. Leave the terminal open while you use the interface.

The terminal will keep showing messages while SimSoM NGen runs. These are normal status updates; you can use the interface while they appear.

## 4. Run a simulation

1. The default population is 10,000 Normal users. You can change this or any other default settings before starting the simulation.
2. Select **Run simulator**. The interface shows setup progress, followed by results as the simulation runs.
3. Once the run finishes, explore the visualization and results. Select **Export results** to save a report or other data you want to keep.

**Export results before starting another run.** Starting a new simulation replaces the previous run's data in the simulator database.

## 5. Stop and start again

To stop the application, return to the terminal and press **Control+C** on either Mac or Windows. Once the services have stopped, run:

```sh
docker compose --profile gui down
```

This stops and removes the application's containers while keeping its database data. You can then close the terminal and Docker Desktop.

To start again later, open Docker Desktop, open a terminal in the same SimSoM folder as in step 3, and run the start command again. Open [http://127.0.0.1:5173](http://127.0.0.1:5173) in your browser.

## If something does not work

- **Docker is not running:** Open Docker Desktop and wait for the engine to start, then try the start command again.
- **The command cannot find a configuration file:** Make sure your terminal is in the extracted folder containing `compose.yaml`.
- **The page does not open:** Check that the start command is still running, wait for startup to finish, and refresh the browser.

For more details, see the [web dashboard documentation](README.md).
