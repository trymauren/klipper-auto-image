## Klipper auto image installer
##
## Selfdocumenting Makefile
## Based on https://github.com/mainsail-crew/klipper-auto-image/blob/main/Makefile


.PHONY: all help install uninstall update install-service


#### Install Paths
USER = $(shell whoami)
REPO_DIR = $(CURDIR)
SYSTEMD = /etc/systemd/system
SERVICE_FILE = $(SYSTEMD)/klipper-auto-image.service
BIN_PATH = /usr/local/bin
PRINTER_DATA_PATH = /home/$(USER)/printer_data
CONF_PATH = $(PRINTER_DATA_PATH)/config
CONF_FILE = $(CONF_PATH)/klipper-auto-image.conf
UV = $(HOME)/.local/bin/uv

all:
	$(MAKE) help

install: ## Install klipper auto image as service
	@if [ "$$(id -u)" -eq 0 ]; then \
		echo "Please run without sudo/not as root"; \
		exit 1; \
	fi
	@if [ ! -x "$(UV)" ]; then \
		echo "uv not found at $(UV). Install it first: https://docs.astral.sh/uv/"; \
		exit 1; \
	fi
	# @sudo apt install python3-picamera2 --no-install-recommends
	# @uv venv --system-site-packages --clear
	# @. .venv/bin/activate
	@printf "\nInstalling Python and dependencies ...\n"
	@"$(UV)" sync
	@$(MAKE) --no-print-directory install-service
	@mkdir -p $(CONF_PATH)
	@if [ -f "$(CONF_FILE)" ]; then \
		printf "\nKeeping existing configuration file $(CONF_FILE)\n"; \
	else \
		printf "\nCopying example configuration file to $(CONF_FILE) ...\n"; \
		cp "$(REPO_DIR)/resources/klipper-auto-image.conf" "$(CONF_FILE)"; \
	fi
	@printf "\nEnabling Klipper auto image service ...\n"
	@sudo systemctl enable klipper-auto-image
	@printf "\nEdit the config file at $(CONF_FILE), then run:\n"
	@printf "\n    sudo systemctl restart klipper-auto-image\n\n"

install-service: ## Writes the service file. Used by install and update
	@printf "\nCopying systemd service file ...\n"
	@sudo cp -f "$(REPO_DIR)/resources/klipper-auto-image.service" $(SERVICE_FILE)
	@sudo sed -i "s|__USER__|$(USER)|g; s|__REPO_DIR__|$(REPO_DIR)|g" $(SERVICE_FILE)
	@# Older installs started the service through a launch script linked here
	@sudo rm -f $(BIN_PATH)/klipper-auto-image
	@sudo systemctl daemon-reload

uninstall: ## Uninstall Klipper auto image. Config file and recorded data is kept.
	@printf "\nStopping and disabling Klipper auto image service ...\n"
	@sudo systemctl disable --now klipper-auto-image || true
	@printf "\nRemoving systemd service file ...\n"
	@sudo rm -f $(SERVICE_FILE)
	@sudo rm -f $(BIN_PATH)/klipper-auto-image
	@sudo systemctl daemon-reload
	@printf "\nKept: $(CONF_FILE) and the recorded data in your output_dir.\n"
	@printf "Delete them yourself if you no longer need them.\n\n"

update: ## Update Klipper auto image via git repository.
	@git fetch && git pull
	@"$(UV)" sync
	@$(MAKE) --no-print-directory install-service
	@sudo systemctl restart klipper-auto-image

help:
	@printf "\nKlipper auto image Install Helper:\n"
	@grep -E -h '\s##\s' $(MAKEFILE_LIST) | sort | awk 'BEGIN {FS = ":.*?## "}; {printf "\033[36m%-20s\033[0m %s\n", $$1, $$2}'
