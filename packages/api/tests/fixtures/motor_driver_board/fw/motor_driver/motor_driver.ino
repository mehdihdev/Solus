// Brushed motor driver, current-controlled. STM32duino style.
#include <Arduino.h>
#include <STM32_CAN.h>

#define ISENSE_PIN PB1

const float ISENSE_GAIN = 20.0f;

STM32_CAN CAN(CAN1, DEF);

void setup() {
  pinMode(PA8, OUTPUT);
  CAN.begin(1000000);
}

void loop() {
  float amps = analogRead(ISENSE_PIN) * ISENSE_GAIN;
  float duty = amps < 10.0f ? 128.0f : 0.0f;
  analogWrite(PA8, duty);
}
