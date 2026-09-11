# Makefile for building and running the helpdesk-tracker application

build-backend:
	docker buildx build --platform linux/amd64 -f Dockerfile -t dato1/helpdesk-tracker-backend:$(VERSION) -t dato1/helpdesk-tracker-backend:latest --push .

build-frontend:
	docker buildx build --platform linux/amd64 -f Dockerfile_frontend -t dato1/helpdesk-tracker-frontend:$(VERSION) -t dato1/helpdesk-tracker-frontend:latest --push .

build-all: build-backend build-frontend

build-all-macos:
	docker buildx build --platform linux/arm64 -f Dockerfile -t dato1/helpdesk-tracker-backend:$(VERSION) -t dato1/helpdesk-tracker-backend:latest --push .
	docker buildx build --platform linux/arm64 -f Dockerfile_frontend -t dato1/helpdesk-tracker-frontend:$(VERSION) -t dato1/helpdesk-tracker-frontend:latest --push .

run-all:
	docker-compose up -d

stop-all:
	docker-compose down

devsecops:
	deploy/dd-push.sh
