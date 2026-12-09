$ErrorActionPreference = 'Stop'
$Invariant = [Globalization.CultureInfo]::InvariantCulture
[void][Reflection.Assembly]::LoadFrom((Join-Path $env:COMFYDECK_SENSOR_DIR 'LibreHardwareMonitorLib.dll'))
$computer = New-Object LibreHardwareMonitor.Hardware.Computer
$computer.IsCpuEnabled = $true
$computer.Open()
try {
    while ($null -ne [Console]::ReadLine()) {
        $samples = foreach ($hardware in $computer.Hardware) {
            $hardware.Update()
            foreach ($sensor in $hardware.Sensors) {
                if ($sensor.SensorType -eq 'Temperature' -and
                    $sensor.Name -match 'Tctl/Tdie|CPU Package|Core Average' -and
                    $sensor.Value -gt 0 -and $sensor.Value -lt 130) {
                    $sensor.Value
                }
            }
        }
        if ($samples) {
            $value = ($samples | Measure-Object -Maximum).Maximum
            [Console]::WriteLine($value.ToString($Invariant))
        } else {
            [Console]::WriteLine('N/A')
        }
    }
} finally {
    $computer.Close()
}