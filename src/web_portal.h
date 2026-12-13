#pragma once
#include <Arduino.h>
#include <WebServer.h>

extern WebServer server;

void setupWebServer();
void stopWebServer();
void handleWebClient();
