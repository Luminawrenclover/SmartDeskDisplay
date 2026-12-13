#pragma once

#include <tiny_websockets/internals/ws_common.hpp>
#include <tiny_websockets/network/tcp_client.hpp>

namespace websockets { namespace network {
  template <class WifiClientImpl> 
  class GenericEspTcpClient : public TcpClient {
  public:
    GenericEspTcpClient(WifiClientImpl c) : client(c) {
      client.setNoDelay(true);
      client.setTimeout(20);
    }
    
    GenericEspTcpClient() {}

    bool connect(const WSString& host, const int port) {
      yield();
      auto didConnect = client.connect(host.c_str(), port);
      _connectionAlive = didConnect;
      _lastConnectionCheck = millis();
      client.setNoDelay(true);
      client.setTimeout(20);
      return didConnect;
    }

    bool poll() {
      yield();
      return client.available();
    }

    bool available() override {
      // Prefer buffered data; polling connected() on every frame can block in
      // lwIP on newer Arduino-ESP32 cores. Cache the liveness check briefly.
      if (client.available() > 0) return true;
      const unsigned long now = millis();
      if (now - _lastConnectionCheck >= 50) {
        _lastConnectionCheck = now;
        _connectionAlive = client.connected();
      }
      return _connectionAlive;
    }

    void send(const WSString& data) override {
      yield();
      client.write(reinterpret_cast<uint8_t*>(const_cast<char*>(data.c_str())), data.size());
      yield();
    }

    void send(const WSString&& data) override {
      yield();
      client.write(reinterpret_cast<uint8_t*>(const_cast<char*>(data.c_str())), data.size());
      yield();
    }

    void send(const uint8_t* data, const uint32_t len) override {
      yield();
      client.write(data, len);
      yield();
    }
    
    WSString readLine() override {
      WSString line = "";

      int ch = -1;

      const uint64_t millisBeforeReadingHeaders = millis();
      while( ch != '\n' && available()) {
        if (millis() - millisBeforeReadingHeaders > _CONNECTION_TIMEOUT) return "";
        ch = client.read();
        if (ch < 0) {
          // 必须让出网络任务，否则分片到达的握手响应可能被误判为协议错误。
          delay(1);
          continue;
        }
        line += (char) ch;
      }

      return line;
    }

    uint32_t read(uint8_t* buffer, const uint32_t len) override {
      yield();
      return client.read(buffer, len);
    }

    void close() override {
      yield();
      client.stop();
      _connectionAlive = false;
    }

    virtual ~GenericEspTcpClient() {
      client.stop();
    }

  protected:
    WifiClientImpl client;
    unsigned long _lastConnectionCheck = 0;
    bool _connectionAlive = false;

    int getSocket() const override {
      return -1;
    }    
  };
}} // websockets::network
